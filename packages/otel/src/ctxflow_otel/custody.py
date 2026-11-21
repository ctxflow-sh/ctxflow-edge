"""Custody: no content leaves the process. Wraps the span exporter (see ADR-006).

A span cannot be changed in `on_end` (and, in SDK 1.45, not in `_on_ending` either), so the
custody rebuilds each finished span with the public API (`ReadableSpan`, `Event`) right before it
reaches the inner exporter.
"""

import hashlib
import hmac
import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Final

from ctxflow_semconv import (
    CUSTODY_HMAC_PREFIX,
    CUSTODY_LEN_PREFIX,
    FILTER_ALLOWED_KEY_PATTERNS,
    FILTER_ALLOWED_KEYS,
    content_kind,
)
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link
from opentelemetry.util.types import AnyValue

__all__ = ["CustodySpanExporter", "redact_attributes", "redact_span"]

_log = logging.getLogger(__name__)
_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(FILTER_ALLOWED_KEYS)
_ALLOWED_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(p) for p in FILTER_ALLOWED_KEY_PATTERNS
)


def _canonical_default(value: object) -> str:
    if isinstance(value, bytes):
        return value.hex()
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _canonical(value: AnyValue) -> str:
    """Deterministic string of a value: a `str` as is, anything else as sorted compact JSON."""
    if isinstance(value, str):
        return value
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_canonical_default,
    )


def _filter_json(value: AnyValue) -> str | None:
    """Keep only the allowed keys of a JSON object; `None` if the value is not a JSON object."""
    parsed: object
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
    elif isinstance(value, Mapping):
        parsed = dict(value)
    else:
        return None
    if not isinstance(parsed, dict):
        return None
    kept = {
        k: v
        for k, v in parsed.items()
        if isinstance(k, str)
        and (k in _ALLOWED_KEYS or any(p.fullmatch(k) for p in _ALLOWED_PATTERNS))
    }
    return json.dumps(kept, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def redact_attributes(attrs: Mapping[str, AnyValue], hmac_key: bytes | None) -> dict[str, AnyValue]:
    """Return a copy of `attrs` without content.

    - `drop` keys (see `ctxflow_semconv.content_kind`) are removed. For each,
      `CUSTODY_LEN_PREFIX + key` holds the length in characters of the canonical string of the
      value (the value itself for a string, compact sorted JSON for anything else), and, if
      `hmac_key` is set, `CUSTODY_HMAC_PREFIX + key` holds the hex HMAC-SHA256 of that string
      (UTF-8).
    - `filter` keys hold a JSON object: only the keys allowed by `FILTER_ALLOWED_KEYS` and
      `FILTER_ALLOWED_KEY_PATTERNS` stay. A value that is not a JSON object is treated as `drop`.
    - Any other key is kept as is.
    """
    out: dict[str, AnyValue] = {}
    for key, value in attrs.items():
        kind = content_kind(key)
        if kind is None:
            out[key] = value
            continue
        if kind == "filter":
            filtered = _filter_json(value)
            if filtered is not None:
                out[key] = filtered
                continue
        text = _canonical(value)
        out[CUSTODY_LEN_PREFIX + key] = len(text)
        if hmac_key is not None:
            out[CUSTODY_HMAC_PREFIX + key] = hmac.new(
                hmac_key, text.encode("utf-8"), hashlib.sha256
            ).hexdigest()
    return out


def _redact_events(events: Sequence[Event], hmac_key: bytes | None) -> list[Event]:
    return [
        Event(e.name, redact_attributes(e.attributes or {}, hmac_key), e.timestamp) for e in events
    ]


def _redact_links(links: Sequence[Link], hmac_key: bytes | None) -> list[Link]:
    return [Link(lk.context, redact_attributes(lk.attributes or {}, hmac_key)) for lk in links]


def redact_span(span: ReadableSpan, hmac_key: bytes | None) -> ReadableSpan:
    """Rebuild `span` with redacted attributes, event attributes and link attributes.

    Every other field is kept. The dropped-attributes/events/links counters are not public
    constructor arguments and are not carried over.
    """
    return ReadableSpan(
        name=span.name,
        context=span.get_span_context(),
        parent=span.parent,
        resource=span.resource,
        attributes=redact_attributes(span.attributes or {}, hmac_key),
        events=_redact_events(span.events, hmac_key),
        links=_redact_links(span.links, hmac_key),
        kind=span.kind,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class CustodySpanExporter(SpanExporter):
    """Redacts every span, then hands it to `inner`. Fails closed: a failing span is dropped."""

    def __init__(self, inner: SpanExporter, hmac_key: bytes | None = None) -> None:
        self._inner = inner
        self._hmac_key = hmac_key
        self._warned = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        safe: list[ReadableSpan] = []
        for span in spans:
            try:
                safe.append(redact_span(span, self._hmac_key))
            except Exception:
                if not self._warned:
                    self._warned = True
                    _log.exception("custody failed on a span; dropping it (logged once)")
        if not safe:
            return SpanExportResult.SUCCESS if not spans else SpanExportResult.FAILURE
        result = self._inner.export(safe)
        if len(safe) < len(spans):
            return SpanExportResult.FAILURE
        return result

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)
