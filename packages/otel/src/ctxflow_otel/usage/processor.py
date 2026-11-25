"""`UsageProcessor`: score each turn in the process, from the text the spans still hold.

It sees every finished span before the custody exporter removes its content. Spans of a trace
are kept (compact records, never the span) until the local root of the turn ends; then the answer
is compared with the retrieved items (`lexical-overlap-v1`) and one `ctxflow.usage` span with ids
and scores goes out. The text never leaves the process.

A local root is a span without parent or with a remote parent. Only a turn with an `agent.turn`
span or a model output is scored (a tool server has neither). Each one closes its own subtree, so
a process that serves several calls of one remote trace scores each call apart. A turn that
retrieves in another process (an MCP server, for example) is scored from the tool result the agent
receives, when it lists items with ids; the server process has no answer and scores nothing.
"""

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from importlib.metadata import version
from typing import Final

from ctxflow_semconv import USAGE_SPAN_NAME
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.trace import Tracer

from ctxflow_otel.usage.emit import emit_usage
from ctxflow_otel.usage.evaluate import evaluate_records
from ctxflow_otel.usage.extract import SpanRecord, extract, from_readable
from ctxflow_otel.usage.score import DEFAULT_THRESHOLD

__all__ = ["UsageProcessor"]

_log = logging.getLogger(__name__)
_MAX_TRACES: Final = 1000
_MAX_BYTES: Final = 64 * 1024 * 1024
_MAX_TRACE_BYTES: Final = 8 * 1024 * 1024
_TTL_S: Final = 300.0


@dataclass(slots=True)
class _Trace:
    """Records of the spans of one trace seen so far, by span id."""

    last_update: float
    records: dict[str, SpanRecord] = field(default_factory=dict)
    nbytes: int = 0
    truncated: bool = False


def _subtree(records: dict[str, SpanRecord], root_id: str) -> list[SpanRecord]:
    """The root record and every record that descends from it, in the order they arrived."""
    children: dict[str, list[str]] = {}
    for record in records.values():
        children.setdefault(record.parent_id, []).append(record.span_id)
    members: set[str] = set()
    pending = [root_id]
    while pending:
        span_id = pending.pop()
        if span_id in records and span_id not in members:
            members.add(span_id)
            pending.extend(children.get(span_id, ()))
    return [r for r in records.values() if r.span_id in members]


def _is_agent_turn(records: list[SpanRecord]) -> bool:
    """An `agent.turn` span or a model output: what tells a turn from a tool call or a request."""
    return any(r.is_agent or r.llm_answer for r in records)


class UsageProcessor(SpanProcessor):
    """Span processor that emits the `ctxflow.usage` span of each finished turn.

    `threshold` is the score at or above which an item counts as used. `provider` is where the
    usage span is created (default: the global provider, resolved when it is needed). Memory is
    bounded: at most 1000 traces, 64 MiB in total and 8 MiB per trace are held, for at most 5
    minutes; past a per-trace limit the text of later spans is dropped and the turn is marked
    incomplete, and an evicted trace is never scored.
    """

    def __init__(
        self, threshold: float = DEFAULT_THRESHOLD, provider: TracerProvider | None = None
    ) -> None:
        """Create the processor (see the class)."""
        self._threshold = threshold
        self._provider = provider
        self._lock = threading.Lock()
        self._traces: OrderedDict[str, _Trace] = OrderedDict()
        self._nbytes = 0
        self._warned = False

    def _tracer(self) -> Tracer:
        name, ver = "ctxflow_otel.usage", version("ctxflow-otel")
        return (self._provider or trace.get_tracer_provider()).get_tracer(name, ver)

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """Nothing to do at start."""

    def on_end(self, span: ReadableSpan) -> None:
        """Record the span; if it closes a local root, score its turn. Never raises."""
        if span.name == USAGE_SPAN_NAME:
            return
        try:
            self._record(span)
        except Exception:
            if not self._warned:
                self._warned = True
                _log.warning("usage evaluation failed on a turn (logged once)", exc_info=True)

    def _record(self, span: ReadableSpan) -> None:
        raw = from_readable(span)
        if raw is None:
            return
        record = extract(raw, tool_results=True)
        turn = self._add(raw.trace_id, record)
        if turn is None or not _is_agent_turn(turn[0]):
            return
        usage = evaluate_records(raw.trace_id, turn[0], record, self._threshold, turn[1])
        if usage is not None:
            emit_usage(self._tracer(), usage)

    def _add(self, trace_id: str, record: SpanRecord) -> tuple[list[SpanRecord], bool] | None:
        """Keep `record`; when it is a local root, take its subtree out and return it."""
        is_root = not record.parent_id or record.remote_parent
        now = time.monotonic()
        with self._lock:
            state = self._traces.get(trace_id)
            if state is None:
                state = self._traces[trace_id] = _Trace(now)
            self._traces.move_to_end(trace_id)
            state.last_update = now
            if state.nbytes + record.nbytes > _MAX_TRACE_BYTES:
                state.truncated = True
                record = replace(record, docs=(), llm_answer=None, output_value=None)
            self._store(state, record)
            result = None
            if is_root:
                tree = _subtree(state.records, record.span_id)
                for item in tree:
                    self._drop(state, item.span_id)
                result = (tree, state.truncated)
                if not state.records:
                    del self._traces[trace_id]
            self._evict(now)
            return result

    def _store(self, state: _Trace, record: SpanRecord) -> None:
        self._drop(state, record.span_id)
        state.records[record.span_id] = record
        state.nbytes += record.nbytes
        self._nbytes += record.nbytes

    def _drop(self, state: _Trace, span_id: str) -> None:
        old = state.records.pop(span_id, None)
        if old is not None:
            state.nbytes -= old.nbytes
            self._nbytes -= old.nbytes

    def _evict(self, now: float) -> None:
        """Forget the least recently updated traces past the count, byte or age limits."""
        while self._traces:
            oldest_id, oldest = next(iter(self._traces.items()))
            if (
                len(self._traces) <= _MAX_TRACES
                and self._nbytes <= _MAX_BYTES
                and now - oldest.last_update < _TTL_S
            ):
                return
            self._nbytes -= oldest.nbytes
            del self._traces[oldest_id]

    def shutdown(self) -> None:
        """Drop what is buffered: a turn whose root never ended is not scored."""
        with self._lock:
            self._traces.clear()
            self._nbytes = 0

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Nothing is queued: usage spans are emitted when the root ends."""
        return True
