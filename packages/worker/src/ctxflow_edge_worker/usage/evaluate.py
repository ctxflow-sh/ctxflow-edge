"""Turn evaluation: pick the answer and the items of a buffered trace and score them."""

from dataclasses import dataclass

from ctxflow_edge_worker.usage.buffer import ReadyTrace
from ctxflow_edge_worker.usage.extract import Doc, Identity, SpanRecord
from ctxflow_edge_worker.usage.score import ItemScore, score_items

__all__ = ["NotEvaluated", "TurnUsage", "evaluate_trace", "not_evaluated_no_text"]


@dataclass(frozen=True, slots=True)
class TurnUsage:
    """Result for one turn. Holds ids and scores only; no text."""

    trace_id: str
    parent_span_id: str
    identity: Identity
    items: tuple[ItemScore, ...]
    threshold: float
    complete: bool
    expected_retrievals: int
    found_retrievals: int


@dataclass(frozen=True, slots=True)
class NotEvaluated:
    """A turn the worker could not score because its text was removed before it. No text kept."""

    trace_id: str
    parent_span_id: str
    identity: Identity
    skipped_items: int


def _merge_docs(docs: list[Doc]) -> dict[str, Doc]:
    """One doc per id, in first-seen order; a later duplicate only fills a missing text/score."""
    merged: dict[str, Doc] = {}
    for doc in docs:
        known = merged.get(doc.item_id)
        merged[doc.item_id] = (
            doc
            if known is None
            else Doc(doc.item_id, known.text or doc.text, known.score or doc.score)
        )
    return merged


def _is_json(text: str) -> bool:
    return text.lstrip().startswith(("{", "["))


def _pick_answer(records: list[SpanRecord], root: SpanRecord | None) -> str | None:
    """The turn's answer text.

    A plain-text `output.value` on the root wins. Otherwise the output of the last model span
    (a root `output.value` that is JSON is usually a whole agent state, with the retrieved
    context inside, which would inflate every score). Otherwise any JSON root output, then the
    `output.value` of the span that ended last.
    """
    if root is not None and root.output_value and not _is_json(root.output_value):
        return root.output_value
    llm = max((r for r in records if r.llm_answer), key=lambda r: r.end_ns, default=None)
    if llm is not None:
        return llm.llm_answer
    if root is not None and root.output_value:
        return root.output_value
    last = max((r for r in records if r.output_value), key=lambda r: r.end_ns, default=None)
    return last.output_value if last else None


def _identity(records: list[SpanRecord], root: SpanRecord | None) -> Identity:
    """First value found per identity field, looking at the root span first."""
    ordered = ([root] if root else []) + records
    return Identity(
        next((r.identity.session_id for r in ordered if r.identity.session_id), None),
        next((r.identity.user_id for r in ordered if r.identity.user_id), None),
        next((r.identity.turn for r in ordered if r.identity.turn is not None), None),
    )


def evaluate_trace(ready: ReadyTrace, threshold: float) -> TurnUsage | None:
    """Score the retrieved items of a trace against its answer.

    `expected_retrievals` counts the retrieval spans; `found_retrievals` those with item text
    (or with no items at all).
    The turn is complete when a root span was seen, nothing was truncated, and every expected
    retrieval and item has text. Returns `None` when there is no answer text.
    """
    records = list(ready.state.spans.values())
    root = ready.root
    answer = _pick_answer(records, root)
    anchor = root or max(records, key=lambda r: r.end_ns, default=None)
    if answer is None or anchor is None:
        return None
    docs = _merge_docs([d for r in records for d in r.docs])
    scorable = [(d.item_id, d.text) for d in docs.values() if d.text]
    retrievals = [r for r in records if r.is_retrieval]
    found = sum(1 for r in retrievals if not r.docs or any(d.text for d in r.docs))
    return TurnUsage(
        trace_id=ready.state.trace_id,
        parent_span_id=anchor.span_id,
        identity=_identity(records, root),
        items=tuple(score_items(answer, scorable, threshold)),
        threshold=threshold,
        complete=(
            root is not None
            and not ready.state.truncated
            and found >= len(retrievals)
            and len(scorable) == len(docs)
        ),
        expected_retrievals=len(retrievals),
        found_retrievals=found,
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
    docs = _merge_docs([d for r in records for d in r.docs])
    return NotEvaluated(
        trace_id=ready.state.trace_id,
        parent_span_id=anchor.span_id,
        identity=_identity(records, root),
        skipped_items=sum(1 for d in docs.values() if not d.text),
    )
