"""Span exporter that completes some spans before they reach the inner exporter.

A span cannot be changed in `on_end` (and, in SDK 1.45, not in `_on_ending` either), so the
exporter rebuilds a finished span with the public API (`ReadableSpan`) right before it reaches the
inner exporter: a retrieval span gets its read-side item identity, and a LangChain root run becomes
an agent turn and a failed model call loses its empty output (`ctxflow_otel.langchain`).
Everything else leaves as it is.
"""

import logging
import os
from collections.abc import Sequence

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.util.types import AnyValue

from ctxflow_otel.langchain import failed_call_attributes, root_run_attributes
from ctxflow_otel.retrieval import item_identity

__all__ = ["ItemIdentityExporter", "bound_worker_export", "rebuild_span"]

_log = logging.getLogger(__name__)

_WORKER_TIMEOUT_S = 2.0  # export timeout (retries included) of a worker's OTLP exporter


class _Bound:
    """The worker process whose export is bounded, and whether its export failed once."""

    pid: int | None = None
    gave_up = False


def bound_worker_export() -> None:
    """Bound the export of this worker process: it gives up after one failed export."""
    # A collector that is down must not slow the ingestion work (every export would wait for its
    # timeout). The OTLP exporter is rebuilt from the environment with a short timeout, which also
    # gives it a fresh HTTP session instead of the one a fork inherited.
    _Bound.pid, _Bound.gave_up = os.getpid(), False


def _worker_gave_up() -> bool:
    return _Bound.gave_up and _Bound.pid == os.getpid()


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
    """Adds `ctxflow.retrieval.item_*` to the retrieval spans, completes the LangChain root
    runs and drops the empty output of failed LangChain model calls, then hands every span to
    `inner`.

    A span that cannot be completed is exported as it was, and the failure is logged once.
    """

    def __init__(self, inner: SpanExporter) -> None:
        """Wrap `inner`."""
        self._inner = inner
        self._warned = False
        self._bounded_pid: int | None = None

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

    def _completed(self, span: ReadableSpan) -> ReadableSpan:
        """`span` with everything this exporter changes."""
        span = self._with_identity(span)
        for complete in (root_run_attributes, failed_call_attributes):
            attributes = complete(span)
            if attributes is not None:
                span = rebuild_span(span, dict(attributes))
        return span

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export `spans`, completed."""
        if _worker_gave_up():
            return SpanExportResult.SUCCESS
        bounded = _Bound.pid == os.getpid()
        if bounded and self._bounded_pid != _Bound.pid and type(self._inner) is OTLPSpanExporter:
            self._inner = OTLPSpanExporter(timeout=_WORKER_TIMEOUT_S)
            self._bounded_pid = _Bound.pid
        try:
            result = self._inner.export([self._completed(span) for span in spans])
        except Exception:
            if not bounded:
                raise
            result = SpanExportResult.FAILURE
        if bounded and result is not SpanExportResult.SUCCESS:
            _Bound.gave_up = True
            _log.warning(
                "span export failed in a worker process: its spans are dropped from now on"
            )
        return result

    def shutdown(self) -> None:
        """Shut the inner exporter down."""
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the inner exporter (nothing to wait for in a worker that gave up)."""
        if _worker_gave_up():
            return True
        return self._inner.force_flush(timeout_millis)
