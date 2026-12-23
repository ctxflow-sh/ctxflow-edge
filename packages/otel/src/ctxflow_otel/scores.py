"""Scores of a trace, sent over HTTP or added to the active span.

`score()` sends one to `POST /v1/scores`; `record_evaluation()` adds one to the active span as the
OpenTelemetry `gen_ai.evaluation.result` event.

`score()` never raises and never blocks: the request runs in a background thread, and every
problem is one warning in the `ctxflow_otel.scores` log, without the key or the text of the score.
"""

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

_TIMEOUT_S: Final = 2.0  # per socket operation
_RETRY_DELAY_S: Final = 0.2
_MAX_RETRY_DELAY_S: Final = 1.0  # cap of `Retry-After`
_ATTEMPTS: Final = 2
_MAX_IN_FLIGHT: Final = 32
_BODY_LIMIT: Final = 65536
_REASON_LIMIT: Final = 200
_HTTP_OK: Final = 200
_HTTP_UNAVAILABLE: Final = 503
_SOURCES: Final = ("end_user", "api")
_TRACE_ID: Final = re.compile(r"(?!0{32})[0-9a-fA-F]{32}")
_SPAN_ID: Final = re.compile(r"(?!0{16})[0-9a-fA-F]{16}")
_CODE: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}")

_slots = threading.BoundedSemaphore(_MAX_IN_FLIGHT)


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
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(value, int | float)
        or isinstance(value, bool)
        or not math.isfinite(value)
    ):
        _log.warning("ctxflow: record_evaluation needs a name and a finite number; nothing written")
        return
    attributes: dict[str, str | float] = {
        GEN_AI_EVALUATION_NAME: name,
        GEN_AI_EVALUATION_SCORE_VALUE: float(value),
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
        secrets = [v for k, v in entry.items() if k in ("text", "comment") and isinstance(v, str)]
        _start(*target, body, Tls.from_env(os.environ), secrets)
    except _Invalid as exc:
        _not_sent(str(exc))
    except Exception as exc:
        _not_sent(type(exc).__name__)


def _not_sent(reason: str) -> None:
    _log.warning("ctxflow: score not sent: %s", reason)


def _start(url: str, headers: dict[str, str], body: bytes, tls: Tls, secrets: list[str]) -> None:
    """Send in a background thread (in this one if the interpreter is shutting down)."""
    if not _slots.acquire(blocking=False):
        _not_sent("too many scores are waiting to be sent")
        return

    def run() -> None:
        try:
            _send(url, headers, body, tls, secrets)
        except Exception as exc:
            _not_sent(type(exc).__name__)
        finally:
            _slots.release()

    try:
        threading.Thread(target=run, name="ctxflow-score", daemon=False).start()
    except RuntimeError:
        run()


def _send(url: str, headers: dict[str, str], body: bytes, tls: Tls, secrets: list[str]) -> None:
    """POST `body`; one retry on a 503 or a connection fault."""
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "user-agent": f"ctxflow-otel/{dist_version('ctxflow-otel')}",
            **headers,
            "content-type": "application/json",
        },
        method="POST",
    )
    handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
    if url.startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=tls.context()))
    opener = urllib.request.build_opener(*handlers)
    for attempt in range(1, _ATTEMPTS + 1):
        delay = _RETRY_DELAY_S
        try:
            with suppress_instrumentation(), opener.open(request, timeout=_TIMEOUT_S) as response:
                _read_answer(response.status, response.read(_BODY_LIMIT), secrets)
            return
        except urllib.error.HTTPError as exc:
            with exc:
                failure = _http_failure(exc.code, exc.read(_BODY_LIMIT))
                if exc.code != _HTTP_UNAVAILABLE:
                    _not_sent(failure)
                    return
                after = exc.headers.get("Retry-After", "")
                if after.isdecimal():
                    delay = min(float(after), _MAX_RETRY_DELAY_S)
        except (OSError, http.client.HTTPException) as exc:
            cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if isinstance(cause, TimeoutError):
                _not_sent("timed out")
                return
            failure = f"connection failed ({type(cause).__name__})"
            if isinstance(cause, ssl.SSLError) or not isinstance(
                cause, OSError | http.client.HTTPException
            ):
                _not_sent(failure)
                return
        if attempt < _ATTEMPTS:
            time.sleep(delay)
    _not_sent(failure)


def _json_object(body: bytes) -> dict[str, object]:
    """`body` as a JSON object; empty if it is not one."""
    try:
        parsed: object = json.loads(body)
    except ValueError:
        return {}
    return {str(k): v for k, v in parsed.items()} if isinstance(parsed, dict) else {}


def _http_failure(status: int, body: bytes) -> str:
    """The status and, if it looks like one, the error code (never the message)."""
    code = _json_object(body).get("code")
    known = isinstance(code, str) and _CODE.fullmatch(code)
    return f"the server answered {status}" + (f" ({code})" if known else "")


def _read_answer(status: int, body: bytes, secrets: list[str]) -> None:
    """Warn about an answer that does not say the score was accepted."""
    answer = _json_object(body)
    errors = answer.get("errors")
    if status != _HTTP_OK or "accepted" not in answer:
        _not_sent(f"unexpected answer from the server ({status})")
        return
    for error in errors if isinstance(errors, list) else []:
        reason = error.get("reason") if isinstance(error, dict) else None
        text = reason if isinstance(reason, str) else "no reason given"
        for secret in secrets:
            text = text.replace(secret, "***")
        shown = "".join(c if c.isprintable() else " " for c in text)[:_REASON_LIMIT]
        _log.warning("ctxflow: score rejected: %s", shown)
