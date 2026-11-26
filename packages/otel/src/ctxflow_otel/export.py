"""Span exporters that rebuild each finished span before the inner exporter (one per custody mode).

A span cannot be changed in `on_end` (and, in SDK 1.45, not in `_on_ending` either), so these
exporters rebuild each finished span with the public API (`ReadableSpan`, `Event`) right before it
reaches the inner exporter. Every exporter declares on the resource the custody mode it applied
(`ctxflow.custody.mode`, ADR-014) and, when it has a key, the key id (`ctxflow.custody.key_id`), so
the core can show both and detect a key mismatch between ingestion and agent.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ctxflow_semconv import (
    CONTENT_HASH_SOURCES,
    CUSTODY_APPLIED,
    CUSTODY_KEY_ID,
    CUSTODY_MODE,
    CustodyMode,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status
from opentelemetry.util.types import AnyValue

from ctxflow_otel.retrieval import item_identity
from ctxflow_otel.seal import seal_span, without_legacy_markers
from ctxflow_otel.text import Hashing, is_keyed, key_id

__all__ = [
    "RebuildingSpanExporter",
    "SpanParts",
    "TextSpanExporter",
    "rebuild_span",
    "with_item_identity",
]

_log = logging.getLogger(__name__)
_identity_warned: list[bool] = []


def rekey_content_hashes(
    attributes: dict[str, AnyValue], raw: Mapping[str, AnyValue], hashing: Hashing, leave: bool
) -> None:
    """Recompute the content hashes with a source on the span (`CONTENT_HASH_SOURCES`: data and
    action hashes) from that text under `hashing`: a value the app set never leaves unkeyed.

    With the key a hash without its source text stays only if it is keyed with it (`is_keyed`).
    With custody and no key they are removed, or left for the collector's custody chain if
    `leave`. With `off` and no key a hash without its source is left as set.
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
            if hashing.key and not is_keyed(attributes[key], hashing.key):
                del attributes[key]
            continue
        digest = hashing.text(text)
        if digest:
            attributes[key] = digest
        else:
            del attributes[key]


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
    """Rebuilds every span (`rebuild`), declares `mode` and the key id on its resource, then hands
    it to `inner`.

    Fails closed: a span whose rebuild fails is dropped and counted.
    """

    def __init__(
        self, inner: SpanExporter, mode: CustodyMode, hmac_key: bytes | None = None
    ) -> None:
        """Wrap `inner`; `mode` and the id of `hmac_key` (if any) are declared on every span's
        resource."""
        self._inner = inner
        self._mode = mode
        self._key_id = key_id(hmac_key) if hmac_key else None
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
        """`resource` plus `ctxflow.custody.mode` and `ctxflow.custody.key_id` (only with a key),
        without `ctxflow.custody.applied` (cached: a provider has one resource)."""
        cached = self._resource
        if cached is not None and cached[0] is resource:
            return cached[1]
        # Only a ctxflow collector says it applied custody: an app value would pass the guard.
        # The key id is always ours: an app value is replaced, or removed when there is no key.
        kept = {
            k: v
            for k, v in resource.attributes.items()
            if k not in (CUSTODY_APPLIED, CUSTODY_KEY_ID)
        }
        declared: dict[str, AnyValue] = {CUSTODY_MODE: self._mode.value}
        if self._key_id:
            declared[CUSTODY_KEY_ID] = self._key_id
        merged = Resource({**kept, **declared}, resource.schema_url)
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
    text hashes, see `Hashing`). With `collector` the content is left to the collector's custody
    chain, which recognizes our keyed values by their key id (`k:<key id>:...`). In both modes the
    data and action hashes are recomputed from their source text (`rekey_content_hashes`), and with
    the key no unkeyed hash or `h:` label leaves (`seal_span` without ids).
    """

    def __init__(
        self, inner: SpanExporter, mode: CustodyMode, hmac_key: bytes | None = None
    ) -> None:
        """Wrap `inner` for `mode` (`off` or `collector`); `hmac_key` keys the text hashes."""
        if mode is CustodyMode.ON:
            raise ValueError("custody on uses CustodySpanExporter")
        super().__init__(inner, mode, hmac_key)
        self._hashing = Hashing(hmac_key or None, custody=False)

    def rebuild(self, span: ReadableSpan, resource: Resource) -> ReadableSpan:
        """With `off`, add the item identity; recompute the data and action hashes."""
        raw = span.attributes or {}
        attributes = without_legacy_markers(raw)
        key = self._hashing.key
        if self.mode is CustodyMode.COLLECTOR:
            rekey_content_hashes(attributes, raw, Hashing(key, True), True)
        else:
            with_item_identity(attributes, raw, self._hashing)
            rekey_content_hashes(attributes, raw, self._hashing, False)
        events: Sequence[Event] = [
            Event(e.name, without_legacy_markers(e.attributes or {}), e.timestamp)
            for e in span.events
        ]
        links: Sequence[Link] = [
            Link(lk.context, without_legacy_markers(lk.attributes or {})) for lk in span.links
        ]
        if key:  # with the key no unkeyed hash or label leaves (ids follow the mode)
            events, links = seal_span(attributes, events, links, key, ids=False)
        parts = SpanParts(attributes, events, links, span.status)
        return rebuild_span(span, parts, resource)
