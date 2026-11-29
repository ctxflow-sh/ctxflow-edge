"""Turn evaluation: pick the answer and the items of a trace's span records and score them.

Pure (no I/O). The SDK processor calls it, and the conformance vectors in
`ctxflow-semconv` (`usage-turns.json`) pin its results.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ctxflow_otel.usage.extract import Doc, Identity, SpanRecord
from ctxflow_otel.usage.score import ItemScore, score_items

__all__ = ["TurnUsage", "evaluate_records", "find_root", "merge_docs", "turn_identity"]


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


def find_root(spans: Iterable[SpanRecord]) -> SpanRecord | None:
    """The turn's root: empty parent or remote-parent flag, else an `agent.turn` span.

    A span whose parent has not arrived yet is not a root: it would end the wait too early.
    """
    records = list(spans)
    tops = [r for r in records if not r.parent_id or r.remote_parent]
    pool = tops or [r for r in records if r.is_agent]
    return max(pool, key=lambda r: r.end_ns, default=None)


def merge_docs(docs: list[Doc]) -> dict[str, Doc]:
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


def _pick_answer(records: Sequence[SpanRecord], root: SpanRecord | None) -> str | None:
    """The turn's answer text.

    A plain-text `output.value` on the root wins, unless it is the repr of a LlamaIndex workflow
    `StopEvent`. Otherwise the output of the last model span (a JSON root `output.value` is
    usually a whole agent state, and the repr holds the whole agent output: both hold more than
    the answer, which would distort every score). Otherwise any JSON root output, then the
    `output.value` of the span that ended last.
    """
    if (
        root is not None
        and root.output_value
        and not root.workflow_repr
        and not _is_json(root.output_value)
    ):
        return root.output_value
    llm = max((r for r in records if r.llm_answer), key=lambda r: r.end_ns, default=None)
    if llm is not None:
        return llm.llm_answer
    if root is not None and root.output_value:
        return root.output_value
    last = max((r for r in records if r.output_value), key=lambda r: r.end_ns, default=None)
    return last.output_value if last else None


def turn_identity(records: Sequence[SpanRecord], root: SpanRecord | None) -> Identity:
    """First value found per identity field, looking at the root span first."""
    ordered = ([root] if root else []) + list(records)
    return Identity(
        next((r.identity.session_id for r in ordered if r.identity.session_id), None),
        next((r.identity.user_id for r in ordered if r.identity.user_id), None),
        next((r.identity.turn for r in ordered if r.identity.turn is not None), None),
    )


def evaluate_records(
    trace_id: str,
    records: Sequence[SpanRecord],
    root: SpanRecord | None,
    threshold: float,
    truncated: bool = False,
) -> TurnUsage | None:
    """Score the retrieved items of a turn against its answer.

    `expected_retrievals` counts the retrieval spans; `found_retrievals` those with item text
    (or with no items at all).
    The turn is complete when a root span was seen, nothing was truncated, and every expected
    retrieval and item has text. Returns `None` when there is no answer text.
    """
    answer = _pick_answer(records, root)
    anchor = root or max(records, key=lambda r: r.end_ns, default=None)
    if answer is None or anchor is None:
        return None
    docs = merge_docs([d for r in records for d in r.docs])
    scorable = [(d.item_id, d.text) for d in docs.values() if d.text]
    retrievals = [r for r in records if r.is_retrieval]
    found = sum(1 for r in retrievals if not r.docs or any(d.text for d in r.docs))
    return TurnUsage(
        trace_id=trace_id,
        parent_span_id=anchor.span_id,
        identity=turn_identity(records, root),
        items=tuple(score_items(answer, scorable, threshold)),
        threshold=threshold,
        complete=(
            root is not None
            and not truncated
            and found >= len(retrievals)
            and len(scorable) == len(docs)
        ),
        expected_retrievals=len(retrievals),
        found_retrievals=found,
    )
