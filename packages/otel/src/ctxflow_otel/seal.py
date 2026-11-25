"""Before the SDK marks a span keyed, every id, hash and `h:` label on it must be keyed (ADR-013).

`ctxflow.custody.hashes=hmac` (and `ctxflow.custody.ids=hmac`) tell the custody collector to keep
the values as they are, so the SDK only vouches for what it computed itself: the spans of its own
tracers (`SDK_SCOPES`) and the item identity its exporter adds. A
value the span inherited (set by the app, or read from a store written without a key) is made
keyed here or removed: hashes go, `h:<12 hex>` labels become `h:` + 12 hex of their HMAC,
`ctxflow.source_hash` in document metadata goes unless that metadata carries
`ctxflow.custody.hashes=hmac` (written by a keyed ingest, see `ingest.common.chunk_metadata`).
"""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping, Sequence
from typing import Final

from ctxflow_semconv import (
    CONTENT_HASH_KEYS,
    CONTENT_HASH_SOURCES,
    CTXFLOW_ID_KEYS,
    CUSTODY_HASHES,
    RETRIEVAL_ITEM_HASHES,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
)
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import Link
from opentelemetry.util.types import AnyValue

from ctxflow_otel.text import Hashing

__all__ = [
    "SDK_SCOPES",
    "own_span",
    "seal_attributes",
    "seal_events",
    "seal_ids",
    "seal_links",
    "seal_span",
    "span_trust",
]

# The tracers whose ids and hashes go through `Hashing`: the SDK's ingest and usage, and the edge
# worker's usage emitter (it uses the same `Hashing`). Not the worker's index observer: raw ids.
SDK_SCOPES: Final[frozenset[str]] = frozenset(
    {"ctxflow_otel.ingest", "ctxflow_otel.usage", "ctxflow.edge.usage"}
)
_KEYED: Final = "hmac"
_LABEL: Final = re.compile(r"h:[0-9a-f]{12}")
_LABEL_KEYS: Final = (SOURCE_ID, SOURCE_VERSION)
_HASH_KEYS: Final[frozenset[str]] = frozenset(CONTENT_HASH_KEYS)


def own_span(span: ReadableSpan) -> bool:
    """True for a span of the SDK's own tracers, whose ids and hashes it computed itself."""
    scope = span.instrumentation_scope
    return scope is not None and scope.name in SDK_SCOPES


def _relabel(value: str, key: bytes | None) -> str | None:
    """`h:<12 hex>` as `h:` + 12 hex of its HMAC (None without a key); any other value as is."""
    if not _LABEL.fullmatch(value):
        return value
    if not key:
        return None
    return "h:" + hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:12]


def _is_metadata(name: str) -> bool:
    return name == "metadata" or name.endswith(".document.metadata")


def _parsed(value: AnyValue | None) -> dict[str, object] | None:
    if isinstance(value, str):
        try:
            loaded: object = json.loads(value)
        except (ValueError, RecursionError):
            return None
    elif isinstance(value, Mapping):
        loaded = dict(value)
    else:
        return None
    return loaded if isinstance(loaded, dict) else None


def _seal_metadata(value: AnyValue, raw: AnyValue | None, key: bytes | None) -> AnyValue:
    """Metadata JSON without inherited unkeyed hashes (see the module); kept if it says keyed."""
    parsed = _parsed(value)
    stored = _parsed(raw) if raw is not None else parsed
    if parsed is None or (key and stored is not None and stored.get(CUSTODY_HASHES) == _KEYED):
        return value
    parsed.pop(SOURCE_HASH, None)
    for name in _LABEL_KEYS:
        label = parsed.get(name)
        if isinstance(label, str):
            new = _relabel(label, key)
            if new is None:
                del parsed[name]
            else:
                parsed[name] = new
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def seal_attributes(
    attributes: dict[str, AnyValue],
    raw: Mapping[str, AnyValue],
    key: bytes | None,
    trusted: frozenset[str],
) -> None:
    """Make the hashes and labels of `attributes` keyed or remove them; `trusted` hash keys stay.

    `raw` is the span's attributes before any rewrite (for the metadata marker).
    """
    for name in list(attributes):
        value = attributes[name]
        if name in _HASH_KEYS and name not in trusted:
            del attributes[name]
        elif name in _LABEL_KEYS and name not in trusted and isinstance(value, str):
            new = _relabel(value, key)
            if new is None:
                del attributes[name]
            else:
                attributes[name] = new
        elif _is_metadata(name):
            attributes[name] = _seal_metadata(value, raw.get(name), key)


def span_trust(
    span: ReadableSpan, attributes: Mapping[str, AnyValue], data_hashes: Sequence[str]
) -> frozenset[str]:
    """Hash and label keys of `attributes` the SDK computed itself (see the module)."""
    raw = span.attributes or {}
    trusted = set(data_hashes)  # recomputed from their source by `rekey_content_hashes`
    if RETRIEVAL_ITEM_HASHES in attributes and RETRIEVAL_ITEM_HASHES not in raw:
        trusted.add(RETRIEVAL_ITEM_HASHES)  # the exporter's item identity
    if own_span(span):
        trusted |= _HASH_KEYS | set(_LABEL_KEYS)
    return frozenset(trusted)


def seal_events(events: Sequence[Event], raw: Sequence[Event], key: bytes | None) -> list[Event]:
    """Events without inherited unkeyed hashes or labels (nothing in an event is trusted)."""
    out: list[Event] = []
    for event, before in zip(events, raw, strict=True):
        attrs = dict(event.attributes or {})
        seal_attributes(attrs, before.attributes or {}, key, frozenset())
        out.append(Event(event.name, attrs, event.timestamp))
    return out


def seal_links(links: Sequence[Link], raw: Sequence[Link], key: bytes | None) -> list[Link]:
    """Links without inherited unkeyed hashes or labels (nothing in a link is trusted)."""
    out: list[Link] = []
    for link, before in zip(links, raw, strict=True):
        attrs = dict(link.attributes or {})
        seal_attributes(attrs, before.attributes or {}, key, frozenset())
        out.append(Link(link.context, attrs))
    return out


def seal_ids(
    attributes: dict[str, AnyValue], raw: Mapping[str, AnyValue], key: bytes | None
) -> None:
    """Custody `on`: our chunk id attributes the app set (present in `raw`) become pseudonyms."""
    rule = Hashing(key, custody=True)
    for name in CTXFLOW_ID_KEYS:
        if name not in raw or name not in attributes:
            continue
        value = raw[name]
        if isinstance(value, str | int) and not isinstance(value, bool):
            pseudonym = rule.item_id(value)
            if pseudonym:
                attributes[name] = pseudonym
            else:
                del attributes[name]
        elif isinstance(value, Sequence):
            attributes[name] = [rule.item_id(v) for v in value]
        else:
            del attributes[name]


def seal_span(
    span: ReadableSpan,
    attributes: dict[str, AnyValue],
    events: Sequence[Event],
    links: Sequence[Link],
    key: bytes | None,
) -> tuple[list[Event], list[Link]]:
    """Seal `attributes` (in place), `events` and `links` of `span` before the keyed markers."""
    present = [k for k in CONTENT_HASH_SOURCES if k in attributes]
    seal_attributes(attributes, span.attributes or {}, key, span_trust(span, attributes, present))
    return seal_events(events, span.events, key), seal_links(links, span.links, key)
