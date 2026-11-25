"""Span exporters that rebuild each finished span before the inner exporter (one per custody mode).

A span cannot be changed in `on_end` (and, in SDK 1.45, not in `_on_ending` either), so these
exporters rebuild each finished span with the public API (`ReadableSpan`, `Event`) right before it
reaches the inner exporter. Every exporter declares the custody mode it applied as the resource
attribute `ctxflow.custody.mode` (ADR-014), so the core can show it.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ctxflow_semconv import CUSTODY_IDS, CUSTODY_MODE, CustodyMode
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status
from opentelemetry.util.types import AnyValue

from ctxflow_otel.retrieval import item_identity
from ctxflow_otel.text import Hashing

__all__ = [
    "RebuildingSpanExporter",
    "SpanParts",
    "TextSpanExporter",
    "rebuild_span",
    "with_item_identity",
]

_log = logging.getLogger(__name__)
_identity_warned: list[bool] = []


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
        """`resource` plus `ctxflow.custody.mode` (cached: a provider has one resource)."""
        cached = self._resource
        if cached is not None and cached[0] is resource:
            return cached[1]
        merged = resource.merge(Resource({CUSTODY_MODE: self._mode.value}))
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
    pseudonymized. With `collector` the span is left as it is for the collector's custody chain.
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
        """With `off`, add the item identity and drop the marker; with `collector`, as it is."""
        if self.mode is CustodyMode.COLLECTOR:
            return super().rebuild(span, resource)
        raw = span.attributes or {}
        attributes = {k: v for k, v in raw.items() if k != CUSTODY_IDS}
        with_item_identity(attributes, raw, self._hashing)
        parts = SpanParts(attributes, span.events, span.links, span.status)
        return rebuild_span(span, parts, resource)
