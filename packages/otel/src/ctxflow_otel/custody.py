"""Custody (`CTXFLOW_CUSTODY=on`): no content leaves the process. Wraps the span exporter.

ADR-006 and ADR-013, optional since ADR-014. The exporter rebuilds each finished span before the
inner exporter (see `ctxflow_otel.export`).
"""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping, Sequence
from typing import Final

from ctxflow_semconv import (
    CUSTODY_HASHES,
    CUSTODY_HMAC_PREFIX,
    CUSTODY_IDS,
    CUSTODY_LEN_PREFIX,
    CUSTODY_STATUS_DESCRIPTION_LEN,
    FILTER_ALLOWED_KEY_PATTERNS,
    FILTER_ALLOWED_KEYS,
    CustodyMode,
    content_kind,
    is_id_key,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.trace import Link, Status
from opentelemetry.util.types import AnyValue

from ctxflow_otel.export import (
    KEYED,
    SDK_ID_KEYS,
    RebuildingSpanExporter,
    SpanParts,
    mark_hashes,
    rebuild_span,
    rekey_content_hashes,
    with_item_identity,
)
from ctxflow_otel.seal import own_span, seal_ids, seal_span
from ctxflow_otel.text import Hashing, as_id, id_hash

__all__ = ["CustodySpanExporter", "redact_attributes", "redact_span"]

CUSTODY_IDS_HMAC: Final = KEYED  # value of `ctxflow.custody.ids`
_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(FILTER_ALLOWED_KEYS)
_ALLOWED_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(p) for p in FILTER_ALLOWED_KEY_PATTERNS
)


def _canonical_default(value: object) -> str:
    if isinstance(value, bytes):
        return value.hex()
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _canonical(value: AnyValue) -> tuple[bytes, int]:
    """Canonical form of a value: `(tagged bytes for the HMAC, length in bytes)`.

    A `str` is its UTF-8 bytes (tag `s:`), `bytes` are used raw (tag `b:`), anything else is sorted
    compact JSON in UTF-8 (tag `j:`). The tag keeps a string and a sequence with the same text
    apart.
    The length is the number of bytes of the form without the tag, as the collector counts them.
    """
    if isinstance(value, str):
        tag, data = b"s:", value.encode("utf-8", "surrogatepass")
    elif isinstance(value, bytes):
        tag, data = b"b:", value
    else:
        text = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=_canonical_default,
        )
        tag, data = b"j:", text.encode("utf-8", "surrogatepass")
    return tag + data, len(data)


def _is_scalar(value: object) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def _filter_json(value: AnyValue) -> str | None:
    """Keep the allowed keys of a JSON object whose value is a scalar or a list of scalars.

    Returns `None` (the caller treats the value as `drop`) if the value is not a JSON object.
    """
    parsed: object
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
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
        and (_is_scalar(v) or (isinstance(v, list) and all(_is_scalar(i) for i in v)))
    }
    return json.dumps(kept, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def redact_attributes(attrs: Mapping[str, AnyValue], hmac_key: bytes | None) -> dict[str, AnyValue]:
    """Return a copy of `attrs` without content.

    - `drop` keys (see `ctxflow_semconv.content_kind`) are removed. For each,
      `CUSTODY_LEN_PREFIX + key` holds the length in bytes of the canonical form of the value, and,
      if `hmac_key` is set (non-empty), `CUSTODY_HMAC_PREFIX + key` holds the hex HMAC-SHA256 of the
      canonical form with a type tag. Canonical form: a string as UTF-8, `bytes` raw, anything else
      as sorted compact JSON in UTF-8. The tag (`s:`, `b:`, `j:`) is part of the HMAC input only.
    - `filter` keys hold a JSON object: only the keys allowed by `FILTER_ALLOWED_KEYS` and
      `FILTER_ALLOWED_KEY_PATTERNS` stay, and only if their value is a scalar or a list of scalars.
      A value that is not a JSON object is treated as `drop`.
    - Id keys (`is_id_key`) become their HMAC under `hmac_key` (`id_hash`), or go without a key.
      An incoming `ctxflow.custody.ids` goes too: only `redact_span` sets it.
    - Any other key is kept as is.
    """
    key_bytes = hmac_key or None
    out: dict[str, AnyValue] = {}
    for key, value in attrs.items():
        if key in (CUSTODY_IDS, CUSTODY_HASHES):
            continue  # only this SDK sets the markers, never an incoming value
        if is_id_key(key):
            hashed = id_hash(as_id(value), key_bytes)
            if hashed is not None:
                out[key] = hashed
            continue
        kind = content_kind(key)
        if kind is None:
            out[key] = value
            continue
        if kind == "filter":
            filtered = _filter_json(value)
            if filtered is not None:
                out[key] = filtered
                continue
        tagged, length = _canonical(value)
        out[CUSTODY_LEN_PREFIX + key] = length
        if key_bytes is not None:
            out[CUSTODY_HMAC_PREFIX + key] = hmac.new(key_bytes, tagged, hashlib.sha256).hexdigest()
    return out


def _redact_events(events: Sequence[Event], hmac_key: bytes | None) -> list[Event]:
    return [
        Event(e.name, redact_attributes(e.attributes or {}, hmac_key), e.timestamp) for e in events
    ]


def _redact_links(links: Sequence[Link], hmac_key: bytes | None) -> list[Link]:
    return [Link(lk.context, redact_attributes(lk.attributes or {}, hmac_key)) for lk in links]


def _keeps_ids(
    attributes: Mapping[str, AnyValue], events: Sequence[Event], links: Sequence[Link]
) -> bool:
    """True if a redacted attribute set, event or link still holds a keyed document or chunk id."""
    groups = [
        attributes,
        *(e.attributes or {} for e in events),
        *(k.attributes or {} for k in links),
    ]
    return any(is_id_key(k) or k in SDK_ID_KEYS for g in groups for k in g)


def redact_span(
    span: ReadableSpan, hmac_key: bytes | None, resource: Resource | None = None
) -> ReadableSpan:
    """Rebuild `span` with redacted attributes, event attributes and link attributes.

    A retrieval span first gets its read-side item identity (keyed ids and text hashes). The status
    description is removed and its length in bytes goes to `CUSTODY_STATUS_DESCRIPTION_LEN`. The
    resource is `resource` if given; every other field is kept (see `rebuild_span`).
    """
    attributes = redact_attributes(span.attributes or {}, hmac_key)
    keyed = Hashing(hmac_key, custody=True)
    with_item_identity(attributes, span.attributes or {}, keyed)
    rekey_content_hashes(attributes, span.attributes or {}, keyed, False)
    if not own_span(span):
        seal_ids(attributes, span.attributes or {}, hmac_key)
    events, links = seal_span(
        span,
        attributes,
        _redact_events(span.events, hmac_key),
        _redact_links(span.links, hmac_key),
        hmac_key,
    )
    if hmac_key and _keeps_ids(attributes, events, links):
        # Set only here, when this SDK replaced the ids: a later custody step must not hash again.
        attributes[CUSTODY_IDS] = CUSTODY_IDS_HMAC
    mark_hashes(attributes, hmac_key)
    status = span.status
    if status.description:
        attributes[CUSTODY_STATUS_DESCRIPTION_LEN] = len(
            status.description.encode("utf-8", "surrogatepass")
        )
        status = Status(status.status_code)
    parts = SpanParts(attributes, events, links, status)
    return rebuild_span(span, parts, resource or span.resource)


class CustodySpanExporter(RebuildingSpanExporter):
    """`CTXFLOW_CUSTODY=on`: redacts every span, then hands it to `inner`. Fails closed: a failing
    span is dropped. Declares `ctxflow.custody.mode=on` on the resource.
    """

    def __init__(self, inner: SpanExporter, hmac_key: bytes | None = None) -> None:
        """Wrap `inner`; `hmac_key` keys ids, hashes and the HMAC of dropped values."""
        super().__init__(inner, CustodyMode.ON)
        self._hmac_key = hmac_key or None

    def rebuild(self, span: ReadableSpan, resource: Resource) -> ReadableSpan:
        """The redacted span (see `redact_span`)."""
        return redact_span(span, self._hmac_key, resource)
