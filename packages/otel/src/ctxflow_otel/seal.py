"""With custody `on` (and, for hashes and labels, whenever the SDK has the key) every id, hash and
label that leaves is keyed with the customer key (ADR-013, ADR-014).

Keyed values are recognizable without state (ADR-014): `k:<key id>:<hex>` (`ctxflow_otel.text`).
A value without our key id on the span, its events or links (set by the app, or read from a store
written without the key) is made keyed or removed: chunk ids become pseudonyms, hashes go (the
data and action hashes are recomputed from their source text first), `h:<12 hex>` labels become
`k:<key id>:<12 hex>` of their HMAC, and `ctxflow.source_hash` in document metadata goes. Without
a key nothing keyed may leave, so all of them go.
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
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
)
from opentelemetry.sdk.trace import Event
from opentelemetry.trace import Link
from opentelemetry.util.types import AnyValue

from ctxflow_otel.text import LEGACY_MARKERS, Hashing, is_keyed, keyed

__all__ = ["relabel", "seal_attributes", "seal_ids", "seal_span", "without_legacy_markers"]

_LABEL: Final = re.compile(r"h:[0-9a-f]{12}|k:[0-9a-f]{8}:[0-9a-f]{12}")
_LABEL_KEYS: Final = (SOURCE_ID, SOURCE_VERSION)
_HASH_KEYS: Final[frozenset[str]] = frozenset(CONTENT_HASH_KEYS)


def relabel(value: str, key: bytes | None) -> str | None:
    """A content-derived label not keyed with `key` as `k:<key id>:` + 12 hex of its HMAC (None
    without a key); a label keyed with `key` and any other label as they are.
    """
    if not _LABEL.fullmatch(value) or is_keyed(value, key, 12):
        return value
    if not key:
        return None
    return keyed(key, hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:12])


def _keyed_only(value: AnyValue, key: bytes | None) -> AnyValue | None:
    """A hash value kept only where it is keyed with `key` (`""` keeps a list position; a list
    with no keyed value goes)."""
    if isinstance(value, str):
        return value if is_keyed(value, key) else None
    if isinstance(value, Sequence):
        kept = [v if is_keyed(v, key) else "" for v in value]
        return kept if any(kept) else None
    return None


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


def _dumps(parsed: dict[str, object]) -> str:
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def without_legacy_markers(attributes: Mapping[str, AnyValue]) -> dict[str, AnyValue]:
    """`attributes` without the markers of earlier builds, also inside document metadata JSON."""
    out: dict[str, AnyValue] = {}
    for name, value in attributes.items():
        if name in LEGACY_MARKERS:
            continue
        if _is_metadata(name):
            parsed = _parsed(value)
            if parsed is not None and any(m in parsed for m in LEGACY_MARKERS):
                for marker in LEGACY_MARKERS:
                    parsed.pop(marker, None)
                value = json.dumps(
                    parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
        out[name] = value
    return out


def _seal_metadata(value: AnyValue, key: bytes | None) -> AnyValue:
    """Document metadata JSON whose `source_hash` and labels are keyed with `key`, or removed;
    without the markers of earlier builds."""
    parsed = _parsed(value)
    if parsed is None:
        return value
    for marker in LEGACY_MARKERS:
        parsed.pop(marker, None)
    if not is_keyed(parsed.get(SOURCE_HASH), key):
        parsed.pop(SOURCE_HASH, None)
    for name in _LABEL_KEYS:
        label = parsed.get(name)
        if isinstance(label, str):
            new = relabel(label, key)
            if new is None:
                del parsed[name]
            else:
                parsed[name] = new
    return _dumps(parsed)


def seal_attributes(attributes: dict[str, AnyValue], key: bytes | None) -> None:
    """Keep only the hashes and labels of `attributes` keyed with `key`; make labels keyed and
    remove the other hashes (see the module).
    """
    for name in list(attributes):
        value = attributes[name]
        new: AnyValue | None = value
        if name in _HASH_KEYS:
            new = _keyed_only(value, key)
        elif name in _LABEL_KEYS and isinstance(value, str):
            new = relabel(value, key)
        elif _is_metadata(name):
            new = _seal_metadata(value, key)
        if new is None:
            del attributes[name]
        else:
            attributes[name] = new


def seal_ids(attributes: dict[str, AnyValue], key: bytes | None) -> None:
    """Our chunk ids as pseudonyms (`Hashing.item_id`: an id keyed with `key` stays as it is)."""
    rule = Hashing(key, custody=True)
    for name in CTXFLOW_ID_KEYS:
        if name not in attributes:
            continue
        value = attributes[name]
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
    attributes: dict[str, AnyValue],
    events: Sequence[Event],
    links: Sequence[Link],
    key: bytes | None,
    ids: bool = True,
) -> tuple[list[Event], list[Link]]:
    """Seal `attributes` (in place), `events` and `links` of a span (see the module). Without
    `ids` (custody `off` with a key: ids leave as stored) only hashes and labels are sealed.
    """

    def seal(attrs: dict[str, AnyValue]) -> None:
        if ids:
            seal_ids(attrs, key)
        seal_attributes(attrs, key)

    seal(attributes)
    sealed_events: list[Event] = []
    for event in events:
        attrs = dict(event.attributes or {})
        seal(attrs)
        sealed_events.append(Event(event.name, attrs, event.timestamp))
    sealed_links: list[Link] = []
    for link in links:
        attrs = dict(link.attributes or {})
        seal(attrs)
        sealed_links.append(Link(link.context, attrs))
    return sealed_events, sealed_links
