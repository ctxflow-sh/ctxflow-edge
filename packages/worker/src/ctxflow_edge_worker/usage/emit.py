"""Emit one `ctxflow.usage` span per turn through the ctxflow-otel pipeline (custody on)."""

import os

import ctxflow_otel
from ctxflow_semconv import (
    GEN_AI_CONVERSATION_ID,
    SESSION_ID,
    TURN,
    USAGE_CHUNK_IDS,
    USAGE_COMPLETE,
    USAGE_EXPECTED_RETRIEVALS,
    USAGE_FOUND_RETRIEVALS,
    USAGE_METHOD,
    USAGE_SCORES,
    USAGE_SPAN_NAME,
    USAGE_THRESHOLD,
    USAGE_USED_CHUNK_IDS,
    USER_ID,
)
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import (
    Link,
    NonRecordingSpan,
    SpanContext,
    Status,
    StatusCode,
    TraceFlags,
    Tracer,
)
from opentelemetry.util.types import AttributeValue

from ctxflow_edge_worker.usage.evaluate import TurnUsage
from ctxflow_edge_worker.usage.score import METHOD

__all__ = ["UsageEmitter", "init_pipeline"]


def init_pipeline() -> TracerProvider:
    """Install the ctxflow SDK pipeline with custody forced on (`OTEL_*` and `CTXFLOW_HMAC_KEY`)."""
    config = ctxflow_otel.Config(custody=True, hmac_key=os.environ.get("CTXFLOW_HMAC_KEY") or None)
    return ctxflow_otel.init(config)


class UsageEmitter:
    """Turns a `TurnUsage` into a `ctxflow.usage` span in the turn's trace (child of its root)."""

    def __init__(self, tracer: Tracer) -> None:
        """Use `tracer` (from the provider that has the custody exporter)."""
        self._tracer = tracer

    def emit(self, usage: TurnUsage) -> None:
        """Emit the span. Attributes: ids, scores, used flags, method, threshold, complete."""
        parent = SpanContext(
            int(usage.trace_id, 16), int(usage.parent_span_id, 16), True, TraceFlags(1)
        )
        context = trace.set_span_in_context(NonRecordingSpan(parent))
        attrs: dict[str, AttributeValue] = {
            USAGE_CHUNK_IDS: [i.item_id for i in usage.items],
            USAGE_SCORES: [i.score for i in usage.items],
            USAGE_USED_CHUNK_IDS: [i.item_id for i in usage.items if i.used],
            USAGE_METHOD: METHOD,
            USAGE_THRESHOLD: usage.threshold,
            USAGE_COMPLETE: usage.complete,
            USAGE_EXPECTED_RETRIEVALS: usage.expected_retrievals,
            USAGE_FOUND_RETRIEVALS: usage.found_retrievals,
        }
        ident = usage.identity
        if ident.session_id:
            attrs[SESSION_ID] = ident.session_id
            attrs[GEN_AI_CONVERSATION_ID] = ident.session_id
        if ident.user_id:
            attrs[USER_ID] = ident.user_id
        if ident.turn is not None:
            attrs[TURN] = ident.turn
        with self._tracer.start_as_current_span(
            USAGE_SPAN_NAME,
            context=context,
            attributes=attrs,
            links=[Link(parent)],
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            if not usage.complete:
                span.set_status(Status(StatusCode.ERROR, "usage incomplete"))
