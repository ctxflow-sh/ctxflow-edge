"""Turn evaluation: pick the answer and the items of a buffered trace and score them."""

from dataclasses import dataclass

from ctxflow_edge_worker.usage.buffer import ReadyTrace
from ctxflow_edge_worker.usage.extract import Doc, Identity, SpanRecord
from ctxflow_edge_worker.usage.score import ItemScore, score_items

__all__ = ["TurnUsage", "evaluate_trace"]


@dataclass(frozen=True, slots=True)
class TurnUsage:
    """Result for one turn. Holds ids and scores only; no text."""

    trace_id: str
    parent_span_id: str
    identity: Identity
    items: tuple[ItemScore, ...]
    threshold: float
    complete: bool
    found_retrievals: int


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


def evaluate_trace(ready: ReadyTrace, threshold: float) -> TurnUsage | None:
    """Score the retrieved items of a trace against its answer.

    The answer is the root span's text if any, else the text of the span that ended last.
    Returns `None` when there is no answer text or no span to hang the result on. An item
    without text is left out of the scores and makes the turn incomplete. The turn is also
    incomplete when the root span never ended.
    """
    state = ready.state
    records = state.records
    root = state.root
    answerers = [r for r in records if r.answer]
    best = (
        root
        if root is not None and root.answer
        else max(answerers, key=lambda r: r.end_ns, default=None)
    )
    anchor = root or max(records, key=lambda r: r.end_ns, default=None)
    if best is None or best.answer is None or anchor is None:
        return None
    answer = best.answer
    docs = _merge_docs([d for r in records for d in r.docs])
    scorable = [(d.item_id, d.text) for d in docs.values() if d.text]
    identity = _identity(records, root)
    return TurnUsage(
        trace_id=state.trace_id,
        parent_span_id=anchor.span_id,
        identity=identity,
        items=tuple(score_items(answer, scorable, threshold)),
        threshold=threshold,
        complete=ready.complete and len(scorable) == len(docs),
        found_retrievals=sum(1 for r in records if r.docs),
    )


def _identity(records: list[SpanRecord], root: SpanRecord | None) -> Identity:
    """First value found per identity field, looking at the root span first."""
    ordered = ([root] if root else []) + records
    return Identity(
        next((r.identity.session_id for r in ordered if r.identity.session_id), None),
        next((r.identity.user_id for r in ordered if r.identity.user_id), None),
        next((r.identity.turn for r in ordered if r.identity.turn is not None), None),
    )
