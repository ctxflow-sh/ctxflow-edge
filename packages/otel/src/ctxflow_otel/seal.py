"""Before the SDK marks a span keyed, every id, hash and `h:` label on it must be keyed (ADR-013).

`ctxflow.custody.hashes=hmac` (and `ctxflow.custody.ids=hmac`) tell the custody collector to keep
the values as they are, so the SDK only vouches for the keyed values it computed in this process
(`ctxflow_otel.text.vouched`: ids, hashes and labels from `Hashing` and the ingest helpers).
Everything else on the span, its events and links (set by the app, or read from a store) is made
keyed here or removed: hashes go, our chunk ids become pseudonyms (custody modes), `h:<12 hex>`
labels become `h:` + 12 hex of their HMAC, `ctxflow.source_hash` in document metadata goes unless
that metadata carries `ctxflow.custody.hashes=hmac` (written by a keyed ingest, see
`ingest.common.chunk_metadata`, which writes it only on a hash it computed).
"""

import hashlib
import hmac
import json
import re
from collections.abc import Mapping, Sequence
from typing import Final

from ctxflow_semconv import (
    CONTENT_HASH_KEYS,
    CTXFLOW_ID_KEYS,
    CUSTODY_HASHES,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
)
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import Link
from opentelemetry.util.types import AnyValue

from ctxflow_otel.text import Hashing, vouched

__all__ = ["seal_attributes", "seal_ids", "seal_span"]

_KEYED: Final = "hmac"
_LABEL: Final = re.compile(r"h:[0-9a-f]{12}")
_LABEL_KEYS: Final = (SOURCE_ID, SOURCE_VERSION)
_HASH_KEYS: Final[frozenset[str]] = frozenset(CONTENT_HASH_KEYS)


def _relabel(value: str, key: bytes | None) -> str | None:
    """A label this process did not compute: `h:<12 hex>` as `h:` + 12 hex of its HMAC (None
    without a key); any other label as is.
    """
    if not _LABEL.fullmatch(value) or vouched(value):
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
    if not vouched(parsed.get(SOURCE_HASH)):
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


def _vouched_only(value: AnyValue) -> AnyValue | None:
    """A hash value kept only where this process computed it (`""` keeps a list position)."""
    if isinstance(value, str):
        return value if vouched(value) else None
    if isinstance(value, Sequence):
        return [v if isinstance(v, str) and vouched(v) else "" for v in value]
    return None


def seal_attributes(
    attributes: dict[str, AnyValue], raw: Mapping[str, AnyValue], key: bytes | None
) -> None:
    """Keep only the hashes and labels of `attributes` this process computed; make the others
    keyed or remove them. `raw` is the attributes before any rewrite (for the metadata marker).
    """
    for name in list(attributes):
        value = attributes[name]
        new: AnyValue | None = value
        if name in _HASH_KEYS:
            new = _vouched_only(value)
        elif name in _LABEL_KEYS and isinstance(value, str):
            new = _relabel(value, key)
        elif _is_metadata(name):
            new = _seal_metadata(value, raw.get(name), key)
        if new is None:
            del attributes[name]
        else:
            attributes[name] = new


def seal_ids(attributes: dict[str, AnyValue], key: bytes | None) -> None:
    """Custody modes: our chunk ids this process did not compute become pseudonyms."""
    rule = Hashing(key, custody=True)
    for name in CTXFLOW_ID_KEYS:
        if name not in attributes:
            continue
        value = attributes[name]
        if isinstance(value, str | int) and not isinstance(value, bool):
            pseudonym = value if vouched(value) else rule.item_id(value)
            if pseudonym:
                attributes[name] = pseudonym
            else:
                del attributes[name]
        elif isinstance(value, Sequence):
            attributes[name] = [v if vouched(v) else rule.item_id(v) for v in value]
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
    seal_attributes(attributes, span.attributes or {}, key)
    sealed_events: list[Event] = []
    for event, before in zip(events, span.events, strict=True):
        attrs = dict(event.attributes or {})
        seal_attributes(attrs, before.attributes or {}, key)
        sealed_events.append(Event(event.name, attrs, event.timestamp))
    sealed_links: list[Link] = []
    for link, original in zip(links, span.links, strict=True):
        attrs = dict(link.attributes or {})
        seal_attributes(attrs, original.attributes or {}, key)
        sealed_links.append(Link(link.context, attrs))
    return sealed_events, sealed_links
