"""Turn evaluation: pick the answer and the items of a buffered trace and score them."""

from dataclasses import dataclass

from ctxflow_otel.usage.evaluate import TurnUsage, evaluate_records, merge_docs, turn_identity

from ctxflow_edge_worker.usage.buffer import ReadyTrace
from ctxflow_edge_worker.usage.extract import Identity

__all__ = ["NotEvaluated", "TurnUsage", "evaluate_trace", "not_evaluated_no_text"]


@dataclass(frozen=True, slots=True)
class NotEvaluated:
    """A turn the worker could not score because its text was removed before it. No text kept."""

    trace_id: str
    parent_span_id: str
    identity: Identity
    skipped_items: int


def evaluate_trace(ready: ReadyTrace, threshold: float) -> TurnUsage | None:
    """Score the retrieved items of a trace against its answer (see `evaluate_records`)."""
    return evaluate_records(
        ready.state.trace_id,
        list(ready.state.spans.values()),
        ready.root,
        threshold,
        ready.state.truncated,
    )


def not_evaluated_no_text(ready: ReadyTrace, usage: TurnUsage | None) -> NotEvaluated | None:
    """The turn as "not evaluated: no text", or `None` when it was evaluated or has text.

    A turn qualifies when it looks like an agent turn (an agent span, a retrieval span, or a
    stripped LLM/CHAIN/AGENT span; not an embedding job or a plain HTTP span), a span of the trace
    had its content removed (`content_stripped`) and the evaluation scored no item (`usage` is
    `None` or has no items, unless it expected no retrieval at all).
    """
    if usage is not None and (usage.items or usage.expected_retrievals == 0):
        return None
    records = list(ready.state.spans.values())
    if not any(r.content_stripped for r in records):
        return None
    if not any(r.is_agent or r.is_retrieval or r.stripped_turn_kind for r in records):
        return None
    root = ready.root
    anchor = root or max(records, key=lambda r: r.end_ns, default=None)
    if anchor is None:
        return None
    docs = merge_docs([d for r in records for d in r.docs])
    return NotEvaluated(
        trace_id=ready.state.trace_id,
        parent_span_id=anchor.span_id,
        identity=turn_identity(records, root),
        skipped_items=sum(1 for d in docs.values() if not d.text),
    )
