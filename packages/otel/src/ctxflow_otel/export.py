"""Span exporters that rebuild each finished span before the inner exporter (one per custody mode).

A span cannot be changed in `on_end` (and, in SDK 1.45, not in `_on_ending` either), so these
exporters rebuild each finished span with the public API (`ReadableSpan`, `Event`) right before it
reaches the inner exporter. Every exporter declares the custody mode it applied as the resource
attribute `ctxflow.custody.mode` (ADR-014), so the core can show it.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from ctxflow_semconv import (
    CONTENT_HASH_SOURCES,
    CTXFLOW_ID_KEYS,
    CUSTODY_APPLIED,
    CUSTODY_HASHES,
    CUSTODY_IDS,
    CUSTODY_MODE,
    OBSERVE_CHUNK_ID,
    CustodyMode,
    is_id_key,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status
from opentelemetry.util.types import AnyValue

from ctxflow_otel.retrieval import item_identity
from ctxflow_otel.seal import seal_ids, seal_span
from ctxflow_otel.text import Hashing

__all__ = [
    "KEYED",
    "SDK_ID_KEYS",
    "RebuildingSpanExporter",
    "SpanParts",
    "TextSpanExporter",
    "rebuild_span",
    "with_item_identity",
]

_log = logging.getLogger(__name__)
_identity_warned: list[bool] = []
KEYED: Final = "hmac"  # value of the markers `ctxflow.custody.ids` and `ctxflow.custody.hashes`
# Our chunk id keys that this SDK writes, always through `Hashing` (keyed with custody). The
# index observer's `ctxflow.observe.chunk_id` is raw: never counted as keyed.
SDK_ID_KEYS: Final[frozenset[str]] = frozenset(CTXFLOW_ID_KEYS) - {OBSERVE_CHUNK_ID}


def rekey_content_hashes(
    attributes: dict[str, AnyValue], raw: Mapping[str, AnyValue], hashing: Hashing, leave: bool
) -> None:
    """Recompute the content hashes with a source on the span (`CONTENT_HASH_SOURCES`: data and
    action hashes) from that text under `hashing`: a value the app set never leaves unkeyed.

    With the key (the span is then marked keyed) a hash without its source text is removed: it
    cannot be checked. With custody and no key they are removed, or left for the collector's
    custody chain if `leave`. With `off` and no key a hash without its source is left as set.
    """
    for key, sources in CONTENT_HASH_SOURCES.items():
        if key not in attributes:
            continue
        text = next((v for k in sources if isinstance(v := raw.get(k), str)), None)
        if hashing.custody and not hashing.key:
            if not leave:
                del attributes[key]
            continue
        if text is None:
            if hashing.key:
                del attributes[key]
            continue
        digest = hashing.text(text)
        if digest:
            attributes[key] = digest
        else:
            del attributes[key]


def mark_hashes(attributes: dict[str, AnyValue], hmac_key: bytes | None) -> None:
    """Set `ctxflow.custody.hashes=hmac` when this SDK has the key (its content hashes and `h:`
    labels are then keyed), else remove any incoming one: only this SDK sets the marker.
    """
    attributes.pop(CUSTODY_HASHES, None)
    if hmac_key:
        attributes[CUSTODY_HASHES] = KEYED


@dataclass(frozen=True, slots=True)
class SpanParts:
    """The fields of a span that an exporter may change before it leaves."""

    attributes: Mapping[str, AnyValue]
    events: Sequence[Event]
    links: Sequence[Link]
    status: Status

    @classmethod
    def of(cls, span: ReadableSpan) -> "SpanParts":
        """The parts of `span` as they are."""
        return cls(span.attributes or {}, span.events, span.links, span.status)


def rebuild_span(span: ReadableSpan, parts: SpanParts, resource: Resource) -> ReadableSpan:
    """A copy of `span` with these parts and resource.

    The span name and every other field are kept. The dropped-attributes/events/links counters are
    not public constructor arguments and are not carried over.
    """
    return ReadableSpan(
        name=span.name,
        context=span.get_span_context(),
        parent=span.parent,
        resource=resource,
        attributes=parts.attributes,
        events=parts.events,
        links=parts.links,
        kind=span.kind,
        status=parts.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def with_item_identity(
    attributes: dict[str, AnyValue], raw: Mapping[str, AnyValue], hashing: Hashing
) -> None:
    """Add the read-side item identity of `raw` (see `ctxflow_otel.retrieval`) to `attributes`.

    The identity is an addition: a failure is logged once and never loses the span.
    """
    try:
        attributes.update(item_identity(raw, hashing))
    except Exception as exc:
        if not _identity_warned:
            _identity_warned.append(True)
            _log.warning(
                "read-side item identity failed on a span (%s, logged once)", type(exc).__name__
            )


class RebuildingSpanExporter(SpanExporter):
    """Rebuilds every span (`rebuild`), declares `mode` on its resource, then hands it to `inner`.

    Fails closed: a span whose rebuild fails is dropped and counted.
    """

    def __init__(self, inner: SpanExporter, mode: CustodyMode) -> None:
        """Wrap `inner`; `mode` is the custody mode declared on every span's resource."""
        self._inner = inner
        self._mode = mode
        self._resource: tuple[Resource, Resource] | None = None
        self._warned = False
        self._dropped = 0

    @property
    def mode(self) -> CustodyMode:
        """The custody mode this exporter applies and declares."""
        return self._mode

    @property
    def dropped_spans(self) -> int:
        """Number of spans dropped because the rebuild failed on them."""
        return self._dropped

    def rebuild(self, span: ReadableSpan, resource: Resource) -> ReadableSpan:
        """The span as it must leave, with `resource` (the declared one)."""
        return rebuild_span(span, SpanParts.of(span), resource)

    def _declared(self, resource: Resource) -> Resource:
        """`resource` plus `ctxflow.custody.mode`, without `ctxflow.custody.applied` (cached: a
        provider has one resource)."""
        cached = self._resource
        if cached is not None and cached[0] is resource:
            return cached[1]
        # Only a ctxflow collector says it applied custody: an app value would pass the guard.
        kept = {k: v for k, v in resource.attributes.items() if k != CUSTODY_APPLIED}
        merged = Resource({**kept, CUSTODY_MODE: self._mode.value}, resource.schema_url)
        self._resource = (resource, merged)
        return merged

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Rebuild and export `spans`; FAILURE if any span had to be dropped."""
        safe: list[ReadableSpan] = []
        for span in spans:
            try:
                safe.append(self.rebuild(span, self._declared(span.resource)))
            except Exception:
                self._dropped += 1
                if not self._warned:
                    self._warned = True
                    _log.exception(
                        "ctxflow export (custody %s) failed on a span; dropping it (logged once)",
                        self._mode.value,
                    )
        if not safe:
            return SpanExportResult.SUCCESS if not spans else SpanExportResult.FAILURE
        result = self._inner.export(safe)
        if len(safe) < len(spans):
            return SpanExportResult.FAILURE
        return result

    def shutdown(self) -> None:
        """Shut the inner exporter down."""
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the inner exporter."""
        return self._inner.force_flush(timeout_millis)


class TextSpanExporter(RebuildingSpanExporter):
    """The exporter of `CTXFLOW_CUSTODY=off` (ADR-014) and `collector`: content leaves as it is.

    With `off` a retrieval span gets its read-side item identity (ids as stored, plain or keyed
    text hashes, see `Hashing`) and an incoming `ctxflow.custody.ids` marker is dropped: no id was
    pseudonymized. With `collector` the content is left to the collector's custody chain; with the
    key, a span that holds our (keyed) chunk ids and no store document id is marked
    `ctxflow.custody.ids=hmac`, so the collector does not hash them again. In both modes
    `ctxflow.custody.hashes=hmac` says the hashes are keyed (see `mark_hashes`).
    """

    def __init__(
        self, inner: SpanExporter, mode: CustodyMode, hmac_key: bytes | None = None
    ) -> None:
        """Wrap `inner` for `mode` (`off` or `collector`); `hmac_key` keys the text hashes."""
        if mode is CustodyMode.ON:
            raise ValueError("custody on uses CustodySpanExporter")
        super().__init__(inner, mode)
        self._hashing = Hashing(hmac_key or None, custody=False)

    def rebuild(self, span: ReadableSpan, resource: Resource) -> ReadableSpan:
        """With `off`, add the item identity; set the markers (see the class)."""
        raw = span.attributes or {}
        key = self._hashing.key
        attributes = {k: v for k, v in raw.items() if k not in (CUSTODY_IDS, CUSTODY_HASHES)}
        if self.mode is CustodyMode.COLLECTOR:
            rekey_content_hashes(attributes, raw, Hashing(key, True), True)
        else:
            with_item_identity(attributes, raw, self._hashing)
            rekey_content_hashes(attributes, raw, self._hashing, False)
        events: Sequence[Event] = span.events
        links: Sequence[Link] = span.links
        if key:  # the span is marked keyed: everything on it must be (see `seal`)
            events, links = seal_span(span, attributes, events, links, key)
            ours = any(k in SDK_ID_KEYS for k in raw) and not any(is_id_key(k) for k in raw)
            if self.mode is CustodyMode.COLLECTOR and ours:
                seal_ids(attributes, key)  # now all keyed: the collector must not hash them again
                attributes[CUSTODY_IDS] = KEYED
        mark_hashes(attributes, key)
        parts = SpanParts(attributes, events, links, span.status)
        return rebuild_span(span, parts, resource)
