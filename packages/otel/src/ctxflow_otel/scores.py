"""Scores of a trace, sent over HTTP or added to the active span.

`score()` sends one to `POST /v1/scores`; `record_evaluation()` adds one to the active span as the
OpenTelemetry `gen_ai.evaluation.result` event.

`score()` never raises and never blocks: the request runs in a background thread, and every
problem is one warning in the `ctxflow_otel.scores` log, without the key or the text of the score.
A send is given up after 5 s in total, and at exit the process waits no longer than that for the
pending ones (another 5 s in all for the scores sent from exit handlers).
"""

import atexit
import codecs
import http.client
import json
import logging
import math
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from ctxflow_semconv import (
    GEN_AI_EVALUATION_EVENT,
    GEN_AI_EVALUATION_EXPLANATION,
    GEN_AI_EVALUATION_NAME,
    GEN_AI_EVALUATION_SCORE_VALUE,
)
from opentelemetry import trace
from opentelemetry.instrumentation.utils import suppress_instrumentation

from ctxflow_otel._scope import warn_once
from ctxflow_otel._version import dist_version
from ctxflow_otel.check import NoRedirect, Tls, traces_target

__all__ = ["current_trace_id", "record_evaluation", "score"]

_log = logging.getLogger(__name__)

# `getaddrinfo` imports the IDNA codec on its first use, which would be in a sending thread: a fork
# at that moment leaves the child a module lock that nothing releases. So it is loaded here.
codecs.lookup("idna")

_ATTEMPT_TIMEOUT_S: Final = 2.0
_DEADLINE_S: Final = 5.0  # of one send, in total, and of all the pending ones at exit
_RETRY_DELAY_S: Final = 0.2
_MAX_RETRY_DELAY_S: Final = 1.0  # cap of `Retry-After`
_ATTEMPTS: Final = 2
_MAX_IN_FLIGHT: Final = 32
_BODY_LIMIT: Final = 65536
_REASON_LIMIT: Final = 200
_FRAGMENT: Final = 8  # a reason with this many characters in a row of a secret is withheld
_CODE_LIMIT: Final = 1_000_000
_USER_AGENT: Final = f"ctxflow-otel/{dist_version('ctxflow-otel')}"
_HTTP_NOT_FOUND: Final = 404
_HTTP_OK: Final = 200
_HTTP_UNAVAILABLE: Final = 503
_SOURCES: Final = ("end_user", "api")
_TRACE_ID: Final = re.compile(r"(?!0{32})[0-9a-fA-F]{32}")
_SPAN_ID: Final = re.compile(r"(?!0{16})[0-9a-fA-F]{16}")


class _State:
    """The sends of this process: the free slots, the running threads and the exit deadline."""

    def __init__(self) -> None:
        self.slots = threading.BoundedSemaphore(_MAX_IN_FLIGHT)
        self.pending: set[threading.Thread] = set()
        self.lock = threading.Lock()
        self.exit_deadline: float | None = None


_state = _State()


def _reset_after_fork() -> None:
    """A child has none of the threads of its parent: it starts with every slot free."""
    global _state  # noqa: PLW0603 - the parent's locks may be held: nothing of it is reused
    _state = _State()


def _wait_at_exit() -> None:
    """Wait for the pending sends; the sends that start from now on share the same deadline."""
    state = _state
    state.exit_deadline = time.monotonic() + _DEADLINE_S
    with state.lock:
        pending = list(state.pending)
    for thread in pending:
        thread.join(max(0.0, state.exit_deadline - time.monotonic()))


atexit.register(_wait_at_exit)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


@dataclass(frozen=True, slots=True)
class _Request:
    """One score ready to be sent. `secrets` are the strings that must never reach a log."""

    url: str
    headers: dict[str, str]
    body: bytes
    opener: urllib.request.OpenerDirector
    secrets: tuple[str, ...]


def current_trace_id() -> str | None:
    """The id (32 hex) of the active trace, to store with an answer and score it later.

    None outside a trace, and in a trace that is sampled out (it is not exported).
    """
    context = trace.get_current_span().get_span_context()
    if not context.is_valid or not context.trace_flags.sampled:
        return None
    return format(context.trace_id, "032x")


def record_evaluation(name: str, value: float, explanation: str | None = None) -> None:
    """Add the `gen_ai.evaluation.result` event to the active span.

    Without a recording span, or with a `name` or `value` that is not valid, nothing is written and
    one warning is logged.
    """
    span = trace.get_current_span()
    if not span.is_recording():
        warn_once(
            "evaluation:no-span",
            "ctxflow: record_evaluation wrote nothing because there is no recording span",
        )
        return
    try:
        number = float(value) if isinstance(value, int | float) else math.nan
    except OverflowError:
        number = math.inf
    if (
        not isinstance(name, str)
        or not name
        or isinstance(value, bool)
        or not math.isfinite(number)
    ):
        _log.warning("ctxflow: record_evaluation needs a name and a finite number; nothing written")
        return
    attributes: dict[str, str | float] = {
        GEN_AI_EVALUATION_NAME: name,
        GEN_AI_EVALUATION_SCORE_VALUE: number,
    }
    if isinstance(explanation, str) and explanation:
        attributes[GEN_AI_EVALUATION_EXPLANATION] = explanation
    span.add_event(GEN_AI_EVALUATION_EVENT, attributes)


class _Invalid(ValueError):
    """An argument of `score()` is not valid. The message names it and never holds its value."""


def _value_field(value: object) -> dict[str, float | bool | str]:
    """The one of `like`, `number` and `text` that the type of `value` chooses."""
    if isinstance(value, bool):
        return {"like": value}
    if isinstance(value, int | float) and 0 <= value <= 1:
        return {"number": value}
    if isinstance(value, str):
        return {"text": value}
    raise _Invalid("value must be a number from 0 to 1, a boolean or text")


def _optional_fields(span_id: object, texts: Mapping[tuple[str, str], object]) -> dict[str, str]:
    """The fields that were given; `texts` maps `(wire key, argument name)` to the argument."""
    fields: dict[str, str] = {}
    if span_id is not None and span_id != "":
        if not isinstance(span_id, str) or not _SPAN_ID.fullmatch(span_id):
            raise _Invalid("span_id must be 16 hex characters")
        fields["spanId"] = span_id.lower()
    for (key, argument), given in texts.items():
        if given is None or given == "":
            continue
        if not isinstance(given, str):
            raise _Invalid(f"{argument} must be text")
        fields[key] = given
    if "itemRef" in fields and "spanId" not in fields:
        raise _Invalid("item_ref needs span_id")
    return fields


def _entry(  # noqa: PLR0913, PLR0917 - one argument per field of the score
    trace_id: object,
    name: object,
    value: object,
    span_id: object,
    item_ref: object,
    comment: object,
    source: object,
    author: object,
) -> dict[str, str | float | bool]:
    """The wire form of one score."""
    if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
        raise _Invalid("trace_id must be 32 hex characters")
    if not isinstance(name, str) or not name:
        raise _Invalid("name must be non-empty text")
    if not isinstance(source, str) or source not in _SOURCES:
        raise _Invalid("source must be end_user or api")
    texts = {("itemRef", "item_ref"): item_ref, ("comment", "comment"): comment}
    texts[("author", "author")] = author
    return {
        "traceId": trace_id.lower(),
        "field": name,
        **_value_field(value),
        **_optional_fields(span_id, texts),
        "source": source,
    }


def _target(env: Mapping[str, str]) -> tuple[str, dict[str, str]] | None:
    """The scores URL and headers, from the settings of the trace exporter; None if not set."""
    specific = env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    base = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not specific and not base:
        return None
    traces_url, headers, _ = traces_target(env)
    parts = urllib.parse.urlsplit(traces_url)
    prefix = parts.path.removesuffix("/")
    prefix = prefix.removesuffix("/v1/traces") if prefix.endswith("/v1/traces") else ""
    url = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc.rpartition("@")[2], f"{prefix}/v1/scores", "", "")
    )
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise _Invalid("the exporter endpoint is not an http(s) URL")
    return url, headers


def score(  # noqa: PLR0913 - the public call: one argument per field of the score
    trace_id: str | None,
    name: str,
    value: float | bool | str,
    *,
    span_id: str | None = None,
    item_ref: str | None = None,
    comment: str | None = None,
    source: Literal["end_user", "api"] = "end_user",
    author: str | None = None,
) -> None:
    """Send one score of a trace to ctxflow, for example the feedback of an end user.

    `value` chooses the kind: a number from 0 to 1, a boolean (like or dislike) or a text. `name`
    is the field it fills. `item_ref` needs `span_id`. It works in any process that has the
    exporter variables (`OTEL_EXPORTER_OTLP_*`); `init()` is not needed. The call returns at once:
    the request runs in a thread that the interpreter waits for at exit. It never raises.
    """
    try:
        if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
            _not_sent("OTEL_SDK_DISABLED is set")
            return
        entry = _entry(trace_id, name, value, span_id, item_ref, comment, source, author)
        target = _target(os.environ)
        if target is None:
            _not_sent("OTEL_EXPORTER_OTLP_ENDPOINT is not set")
            return
        body = json.dumps({"scores": [entry]}, allow_nan=False).encode()
        url, headers = target
        texts = [v for k, v in entry.items() if k in ("text", "comment") and isinstance(v, str)]
        keys = [part for v in headers.values() for part in (v, *v.split()[-1:])]
        secrets = tuple(secret for secret in (*keys, *texts) if secret)
        _start(_Request(url, headers, body, _opener(url), secrets))
    except _Invalid as exc:
        _not_sent(str(exc))
    except Exception as exc:
        _not_sent(type(exc).__name__)


def _not_sent(reason: str) -> None:
    _log.warning("ctxflow: score not sent: %s", reason)


def _opener(url: str) -> urllib.request.OpenerDirector:
    """An opener for `url` that follows no redirect."""
    # Built by the caller: it loads the CA certificates, and a fork while a sending thread does
    # that leaves the child unable to.
    handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
    if url.startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=Tls.from_env(os.environ).context()))
    return urllib.request.build_opener(*handlers)


def _start(request: _Request) -> None:
    """Send in a background thread; in this one once the exit handlers have started."""
    state = _state
    if not state.slots.acquire(blocking=False):
        _not_sent("too many scores are waiting to be sent")
        return
    if state.exit_deadline is not None:
        _supervise(state, request, state.exit_deadline)
        return
    deadline = time.monotonic() + _DEADLINE_S
    thread = threading.Thread(
        target=_supervise, args=(state, request, deadline), name="ctxflow-score", daemon=False
    )
    with state.lock:
        state.pending.add(thread)
    try:
        thread.start()
    except Exception:  # no new thread: send in this one, which also releases the slot
        with state.lock:
            state.pending.discard(thread)
        _supervise(state, request, deadline)


def _supervise(state: _State, request: _Request, deadline: float) -> None:
    """Run the send until `deadline`, then give it up and log what happened.

    The I/O runs in a daemon thread: no socket timeout bounds a server that answers byte by byte,
    or a slow name resolution. A given-up send keeps its slot until its thread ends.
    """
    problems: list[str] = []

    def work() -> None:
        try:
            problems.extend(_send(request, deadline))
        except TimeoutError:
            problems.append("ctxflow: score not sent: timed out")
        except Exception as exc:
            problems.append(f"ctxflow: score not sent: {type(exc).__name__}")
        finally:
            state.slots.release()

    started = False  # once true, the worker releases the slot
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _not_sent("the process is exiting")
            return
        worker = threading.Thread(target=work, name="ctxflow-score-io", daemon=True)
        worker.start()
        started = True
        worker.join(remaining)
        if worker.is_alive():
            _not_sent("timed out")
            return
        for problem in problems:
            _log.warning("%s", problem)
    except Exception as exc:
        _not_sent(type(exc).__name__)
    finally:
        if not started:
            state.slots.release()
        with state.lock:
            state.pending.discard(threading.current_thread())


def _send(request: _Request, deadline: float) -> list[str]:
    """POST the score, with one retry on a 503 or a connection fault; the warnings to log."""
    post = urllib.request.Request(
        request.url,
        data=request.body,
        headers={
            "user-agent": _USER_AGENT,
            **request.headers,
            "content-type": "application/json",
        },
        method="POST",
    )
    failure = "timed out"
    for attempt in range(1, _ATTEMPTS + 1):
        delay = _RETRY_DELAY_S
        attempt_deadline = min(deadline, time.monotonic() + _ATTEMPT_TIMEOUT_S)
        timeout = max(0.001, attempt_deadline - time.monotonic())
        try:
            with suppress_instrumentation(), request.opener.open(post, timeout=timeout) as response:
                body = _read(response, attempt_deadline)
                return _read_answer(response.status, body, request.secrets)
        except urllib.error.HTTPError as exc:
            with exc:
                failure = _http_failure(exc.code, _read(exc, attempt_deadline))
                if exc.code != _HTTP_UNAVAILABLE:
                    break
                after = exc.headers.get("Retry-After", "")
                if after.isdecimal():
                    delay = min(float(after), _MAX_RETRY_DELAY_S)
        except (OSError, http.client.HTTPException) as exc:
            cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if isinstance(cause, TimeoutError):
                failure = "timed out"
                break
            failure = f"connection failed ({type(cause).__name__})"
            if isinstance(cause, ssl.SSLError) or not isinstance(
                cause, OSError | http.client.HTTPException
            ):
                break
        if attempt == _ATTEMPTS or time.monotonic() + delay >= deadline:
            break
        time.sleep(delay)
    return [f"ctxflow: score not sent: {failure}"]


def _read(response: http.client.HTTPResponse | urllib.error.HTTPError, deadline: float) -> bytes:
    """The body, up to the limit; `TimeoutError` if it is still coming at `deadline`."""
    body = bytearray()
    while len(body) < _BODY_LIMIT:
        chunk = response.read1(_BODY_LIMIT - len(body))
        if not chunk:
            break
        body += chunk
        if time.monotonic() >= deadline:
            raise TimeoutError
    return bytes(body)


def _json_object(body: bytes) -> dict[str, object]:
    """`body` as a JSON object; empty if it is not one."""
    try:
        parsed: object = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return {str(k): v for k, v in parsed.items()} if isinstance(parsed, dict) else {}


def _http_failure(status: int, body: bytes) -> str:
    """The status and the error code if it is a number: nothing else of the answer is logged."""
    code = _json_object(body).get("code")
    numbered = type(code) is int and 0 <= code < _CODE_LIMIT
    failure = f"the server answered {status}" + (f" (code {code})" if numbered else "")
    if status == _HTTP_NOT_FOUND:
        failure += (
            ": check that the endpoint is a ctxflow server that accepts scores, not a collector"
        )
    return failure


def _safe_reason(reason: str, secrets: tuple[str, ...]) -> str:
    """`reason` from the server without the secrets, printable and short.

    It is withheld whole if a piece of a secret is still in it (a cut or recased echo).
    """
    for secret in sorted(secrets, key=len, reverse=True):
        reason = reason.replace(secret, "***")
    shown = "".join(c if c.isprintable() else " " for c in reason[:_REASON_LIMIT])
    lowered = shown.lower()
    pieces = [lowered[i : i + _FRAGMENT] for i in range(len(lowered) - _FRAGMENT + 1)]
    for secret in secrets:
        folded = secret.lower()
        if any(piece in folded for piece in pieces):
            return "reason withheld"
    return shown


def _read_answer(status: int, body: bytes, secrets: tuple[str, ...]) -> list[str]:
    """The warnings for an answer that does not say the score was accepted."""
    answer = _json_object(body)
    errors = answer.get("errors")
    if status != _HTTP_OK or "accepted" not in answer:
        return [f"ctxflow: score not sent: unexpected answer from the server ({status})"]
    warnings = []
    for error in errors if isinstance(errors, list) else []:
        reason = error.get("reason") if isinstance(error, dict) else None
        text = _safe_reason(reason, secrets) if isinstance(reason, str) else "no reason given"
        warnings.append(f"ctxflow: score rejected: {text}")
    return warnings[:1]
