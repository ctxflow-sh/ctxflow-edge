"""Span exporter that adds the read-side item identity to retrieval spans before the inner exporter.

A span cannot be changed in `on_end` (and, in SDK 1.45, not in `_on_ending` either), so the
exporter rebuilds a finished retrieval span with the public API (`ReadableSpan`) right before it
reaches the inner exporter. Everything else leaves as it is (ADR-016: no custody).
"""

import logging
from collections.abc import Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.util.types import AnyValue

from ctxflow_otel.retrieval import item_identity

__all__ = ["ItemIdentityExporter", "rebuild_span"]

_log = logging.getLogger(__name__)


def rebuild_span(span: ReadableSpan, attributes: dict[str, AnyValue]) -> ReadableSpan:
    """A copy of `span` with these attributes.

    The span name and every other field are kept. The dropped-attributes/events/links counters are
    not public constructor arguments and are not carried over.
    """
    return ReadableSpan(
        name=span.name,
        context=span.get_span_context(),
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=span.events,
        links=span.links,
        kind=span.kind,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class ItemIdentityExporter(SpanExporter):
    """Adds `ctxflow.retrieval.item_*` to the retrieval spans, then hands every span to `inner`.

    The identity is an addition: a span it cannot be added to is exported as it is, and the
    failure is logged once.
    """

    def __init__(self, inner: SpanExporter) -> None:
        """Wrap `inner`."""
        self._inner = inner
        self._warned = False

    def _with_identity(self, span: ReadableSpan) -> ReadableSpan:
        """`span` with its item identity, or `span` itself if it returned no items or failed."""
        try:
            raw = span.attributes or {}
            added = item_identity(raw)
            if not added:
                return span
            return rebuild_span(span, {**raw, **added})
        except Exception as exc:
            if not self._warned:
                self._warned = True
                _log.warning(
                    "read-side item identity failed on a span (%s, logged once)", type(exc).__name__
                )
            return span

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export `spans` with the item identity of the retrieval ones."""
        return self._inner.export([self._with_identity(span) for span in spans])

    def shutdown(self) -> None:
        """Shut the inner exporter down."""
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the inner exporter."""
        return self._inner.force_flush(timeout_millis)
