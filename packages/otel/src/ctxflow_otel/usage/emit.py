"""Build and emit the `ctxflow.usage` span (signal S7) of one turn: ids, scores and flags only."""

from typing import Protocol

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

from ctxflow_otel.text import Hashing
from ctxflow_otel.usage.evaluate import TurnUsage
from ctxflow_otel.usage.extract import Identity
from ctxflow_otel.usage.score import METHOD

__all__ = ["emit_span", "emit_usage", "usage_attributes"]


def usage_attributes(usage: TurnUsage, hashing: Hashing) -> dict[str, AttributeValue]:
    """Attributes of the usage span: ids, scores, used flags, method, threshold, completeness.

    The ids are the chunk ids as `hashing` exports them (keyed pseudonyms with custody, as stored
    without), the same ones the retrieval and ingest spans carry, so the core joins them.
    """
    ids = {i.item_id: hashing.item_id(i.item_id) for i in usage.items}
    return {
        USAGE_CHUNK_IDS: [ids[i.item_id] for i in usage.items],
        USAGE_SCORES: [i.score for i in usage.items],
        USAGE_USED_CHUNK_IDS: [ids[i.item_id] for i in usage.items if i.used],
        USAGE_METHOD: METHOD,
        USAGE_THRESHOLD: usage.threshold,
        USAGE_COMPLETE: usage.complete,
        USAGE_EXPECTED_RETRIEVALS: usage.expected_retrievals,
        USAGE_FOUND_RETRIEVALS: usage.found_retrievals,
    }


class Anchored(Protocol):
    """A result that belongs to a turn: its trace, the span it hangs from and its identity."""

    @property
    def trace_id(self) -> str:
        """Trace of the turn."""

    @property
    def parent_span_id(self) -> str:
        """Span the usage span is a child of."""

    @property
    def identity(self) -> Identity:
        """Session, user and turn number found on the turn."""


def emit_span(
    tracer: Tracer, turn: Anchored, attrs: dict[str, AttributeValue], error: str | None
) -> None:
    """Emit a `ctxflow.usage` span as a child of (and linked to) the turn's span."""
    parent = SpanContext(int(turn.trace_id, 16), int(turn.parent_span_id, 16), True, TraceFlags(1))
    context = trace.set_span_in_context(NonRecordingSpan(parent))
    ident = turn.identity
    if ident.session_id:
        attrs[SESSION_ID] = ident.session_id
        attrs[GEN_AI_CONVERSATION_ID] = ident.session_id
    if ident.user_id:
        attrs[USER_ID] = ident.user_id
    if ident.turn is not None:
        attrs[TURN] = ident.turn
    with tracer.start_as_current_span(
        USAGE_SPAN_NAME,
        context=context,
        attributes=attrs,
        links=[Link(parent)],
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        if error is not None:
            span.set_status(Status(StatusCode.ERROR, error))


def emit_usage(tracer: Tracer, usage: TurnUsage, hashing: Hashing) -> None:
    """Emit the span of a scored turn (status ERROR "usage incomplete" when it is not complete)."""
    error = None if usage.complete else "usage incomplete"
    emit_span(tracer, usage, usage_attributes(usage, hashing), error)
