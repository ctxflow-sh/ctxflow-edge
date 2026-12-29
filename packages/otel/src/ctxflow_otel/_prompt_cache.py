"""The prompts downloaded from ctxflow, one copy per name and process.

A fresh copy makes no request. An older one is served at once and downloaded again in the
background, only because the app asked for it. With no copy, the callers wait for the one download
of the name. A download runs in daemon threads, with no context of the app, and it never raises.
"""

import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Final

from opentelemetry import context
from opentelemetry.context import Context
from opentelemetry.instrumentation.utils import suppress_instrumentation

from ctxflow_otel._http import (
    Bounds,
    Cutoff,
    Reply,
    Tls,
    core_url,
    error_reason,
    request,
    sibling_url,
    traces_target,
    within_deadline,
)

__all__ = ["Answer", "PromptCache", "State", "Variant", "Wait", "cache", "parse_answer"]

_log = logging.getLogger(__name__)

_FRESH_S: Final = 60.0
_TIMEOUT_S: Final = 2.0  # of a download, in total
_FIRST_RETRY_S: Final = 10.0  # after a failed download with no copy
_REFRESH_RETRY_S: Final = 60.0  # after a failed download with a copy
_WAKE_S: Final = 0.05  # a waiter outlives the download a little, to see why it failed
_BODY_LIMIT: Final = 16 * 1024 * 1024  # over 10 variants of 100,000 characters, all escaped
_MAX_NAMES: Final = 1000  # kept in memory; the one used longest ago leaves first
_MAX_VERSION: Final = 2**31 - 1
_TOTAL_WEIGHT: Final = 100
_OK: Final = 200
_NOT_MODIFIED: Final = 304
_PROMPTS_PATH: Final = "v1/prompts/"
_HTTP_CAUSES: Final = {
    401: "HTTP 401 (the key was not accepted)",
    404: "HTTP 404 (nothing with this name is published for the key, or the server does not "
    "support prompt download)",
}


@dataclass(frozen=True, slots=True)
class Variant:
    """One published version of a prompt and its share of the traffic."""

    version: int
    weight: int
    text: str


@dataclass(frozen=True, slots=True)
class Answer:
    """What the server has live for a prompt; the variants are in ascending version."""

    seed: str
    variants: tuple[Variant, ...]
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class Wait:
    """A download to wait for, and for how long."""

    done: Future[None]
    timeout: float


class _Failed(Exception):
    """A download that gave nothing. `cause` groups the warnings (not configured, no answer, each
    HTTP status, body not valid); the message is the detail. Neither holds a key. `paused`: the
    process could not run while it waited (a freeze, or a busy process)."""

    def __init__(self, cause: str, detail: str | None = None, *, paused: bool = False) -> None:
        super().__init__(detail or cause)
        self.cause = cause
        self.paused = paused


class State:
    """What the process knows of one prompt."""

    def __init__(self) -> None:
        self.answer: Answer | None = None
        self.fetched_at = 0.0
        self.retry_at = 0.0  # no download before this time
        self.pending: Future[None] | None = None
        self.deadline = 0.0  # of the pending download
        self.cause = ""  # of the last failed download
        self.forgiven = False  # a pause, since the last good download
        self.warned: set[str] = set()  # causes already logged (`_Failed.cause`)


def _integer(value: object, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError("not an integer in range")
    return value


def _variant(value: object) -> Variant:
    if not isinstance(value, dict) or not isinstance(value.get("text"), str):
        raise ValueError("a variant is not an object with a text")
    return Variant(
        _integer(value.get("version"), _MAX_VERSION),
        _integer(value.get("weight"), _TOTAL_WEIGHT),
        value["text"],
    )


def parse_answer(body: bytes, etag: str | None = None) -> Answer:
    """The `Answer` of a download body; `ValueError` if it is not one that can be used: not JSON,
    no seed, no variants, a repeated version or weights that do not sum 100."""
    try:
        parsed: object = json.loads(body)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(parsed, dict):
        raise ValueError("not an object")
    seed, items = parsed.get("seed"), parsed.get("variants")
    if not isinstance(seed, str) or not isinstance(items, list):
        raise ValueError("no seed or no variants")
    variants = sorted((_variant(item) for item in items), key=lambda v: v.version)
    if len({v.version for v in variants}) != len(variants):
        raise ValueError("a version is repeated")
    if sum(v.weight for v in variants) != _TOTAL_WEIGHT:
        raise ValueError("the weights do not sum 100")
    return Answer(seed, tuple(variants), etag)


def _target(env: Mapping[str, str], name: str) -> tuple[str, str, Tls]:
    """The URL, `Authorization` and TLS files of the download of `name`."""
    endpoint = env.get("CTXFLOW_CORE_ENDPOINT", "").strip()
    api_key = env.get("CTXFLOW_API_KEY", "").strip()
    if endpoint and api_key:
        found = core_url(endpoint, _PROMPTS_PATH + name)
        authorization, tls = f"Bearer {api_key}", Tls()
    else:
        url, headers, _ = traces_target(env)
        found = sibling_url(url, _PROMPTS_PATH + name)
        authorization, tls = headers.get("authorization", ""), Tls.from_env(env)
    if found is None or not authorization:
        raise _Failed(
            "not configured",
            "not configured: set CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY, or an OTLP traces "
            "endpoint ending in /v1/traces with its Authorization header",
        )
    return found, authorization, tls


def _get(name: str, etag: str | None, cutoff: Cutoff) -> Reply:
    """The request of a download, with nothing of the app: no span, trace header or baggage."""
    url, authorization, tls = _target(os.environ, name)
    headers = {"Authorization": authorization, "Accept": "application/json"}
    if etag is not None:
        headers["If-None-Match"] = etag
    token = context.attach(Context())
    try:
        with suppress_instrumentation():
            bounds = Bounds(_TIMEOUT_S, _BODY_LIMIT + 1, cutoff)
            return request(url, headers, tls, None, bounds)
    finally:
        cutoff.close()
        context.detach(token)


def _download(name: str, copy: Answer | None) -> Answer:
    """The live answer of `name` (`copy` itself if it has not changed), or `_Failed`."""
    etag = copy.etag if copy is not None else None
    cutoff = Cutoff()
    paused = threading.Event()
    reply = within_deadline(
        lambda: _get(name, etag, cutoff), _TIMEOUT_S, "ctxflow-prompt-request", paused
    )
    if reply is None:
        cutoff.cut()
        raise _Failed("no answer", "timed out", paused=paused.is_set())
    if isinstance(reply, _Failed):
        raise reply
    if isinstance(reply, Exception):
        raise _Failed("no answer", error_reason(reply), paused=paused.is_set())
    if reply.status == _NOT_MODIFIED and copy is not None:
        return copy
    if reply.status != _OK:
        raise _Failed(f"HTTP {reply.status}", _HTTP_CAUSES.get(reply.status))
    if len(reply.body) > _BODY_LIMIT:
        raise _Failed("body not valid", "invalid answer: the body is too large")
    try:
        return parse_answer(reply.body, reply.headers.get("ETag"))
    except ValueError:
        raise _Failed("body not valid", "invalid answer") from None


class PromptCache:
    """The copies of the prompts of this process. Thread safe, and usable after a fork."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """`clock` gives seconds that never go back."""
        self._clock = clock
        self._lock = threading.Lock()
        self._states: OrderedDict[str, State] = OrderedDict()  # the last used at the end
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self._after_fork)

    def prepare(self, name: str) -> tuple[State, Wait | None]:
        """Start the download that `name` needs now, if any. Gives what to `peek` and what to wait
        for before: nothing when there is a copy or the last first download failed."""
        with self._lock:
            state = self._use(name)
            now = self._clock()
            stale = state.answer is None or now - state.fetched_at >= _FRESH_S
            start = stale and state.pending is None and now >= state.retry_at
            if start:
                state.pending, state.deadline = Future(), now + _TIMEOUT_S
                state.pending.set_running_or_notify_cancel()
            done, copy = state.pending, state.answer
            remaining = state.deadline - now
        if start and done is not None:
            self._start(name, state, done)
        if copy is not None or done is None or remaining <= 0:
            return state, None
        return state, Wait(done, remaining + _WAKE_S)

    def peek(self, state: State) -> tuple[Answer | None, str]:
        """The copy of `state` and, without one, why there is none."""
        with self._lock:
            if state.answer is None:
                return None, state.cause or "timed out"
            return state.answer, ""

    def _use(self, name: str) -> State:
        """The state of `name`, now the last used; call with the lock."""
        state = self._states.get(name)
        if state is None:
            state = self._states[name] = State()
            if len(self._states) > _MAX_NAMES:
                self._states.popitem(last=False)
        else:
            self._states.move_to_end(name)
        return state

    def _start(self, name: str, state: State, done: Future[None]) -> None:
        worker = threading.Thread(
            target=self._run, args=(name, state, done), name="ctxflow-prompt", daemon=True
        )
        try:
            worker.start()
        except RuntimeError:  # no more threads, or the interpreter is exiting
            self._finish(name, state, done, _Failed("no answer", "no thread for the download"))

    def _run(self, name: str, state: State, done: Future[None]) -> None:
        try:
            answer = _download(name, state.answer)
        except _Failed as exc:
            self._finish(name, state, done, exc)
        except Exception as exc:  # the app must never see a failure of the download
            self._finish(name, state, done, _Failed("no answer", error_reason(exc)))
        else:
            self._finish(name, state, done, answer)

    def _finish(
        self, name: str, state: State, done: Future[None], outcome: Answer | _Failed
    ) -> None:
        warn = False
        with self._lock:
            now = self._clock()
            if isinstance(outcome, Answer):
                state.answer, state.fetched_at, state.retry_at = outcome, now, 0.0
                state.cause, state.forgiven = "", False
            elif outcome.paused and state.answer is not None and not state.forgiven:
                # No wait and no warning, once: a busy process looks the same as a freeze.
                state.cause, state.forgiven = str(outcome), True
            else:
                state.cause = str(outcome)
                first = state.answer is None
                state.retry_at = now + (_FIRST_RETRY_S if first else _REFRESH_RETRY_S)
                warn = outcome.cause not in state.warned
                state.warned.add(outcome.cause)
            state.pending = None
        done.set_result(None)  # first: nothing that waits depends on the logging
        if warn:
            using = "the fallback, if any" if state.answer is None else "the last copy"
            _log.warning(
                "ctxflow: download of prompt %r failed: %s. Using %s.", name, outcome, using
            )

    def _after_fork(self) -> None:
        """In the child of a fork the threads are gone: forget the downloads, keep the copies."""
        self._lock = threading.Lock()
        for state in self._states.values():
            state.pending = None


cache = PromptCache()
