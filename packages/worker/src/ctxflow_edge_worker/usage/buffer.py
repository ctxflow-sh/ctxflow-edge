"""Bounded in-memory buffer of the traces being assembled. Thread safe."""

import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Final

from ctxflow_edge_worker.config import UsageConfig
from ctxflow_edge_worker.usage.extract import SpanRecord

__all__ = ["BufferStats", "ReadyTrace", "TraceBuffer", "TraceState", "find_root"]

_MEMORY: Final = 10_000  # ids of finished or dropped traces remembered


@dataclass(slots=True)
class TraceState:
    """Span records of one trace and the clocks that decide when it is ready."""

    trace_id: str
    first_seen: float
    last_update: float
    spans: dict[str, SpanRecord] = field(default_factory=dict)
    nbytes: int = 0
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class ReadyTrace:
    """A trace taken out of the buffer. `root` is None when no turn root span was seen."""

    state: TraceState
    root: SpanRecord | None


@dataclass(slots=True)
class BufferStats:
    """Counters of the buffer (monotonic) and its current size."""

    traces: int = 0
    nbytes: int = 0
    dropped_capacity: int = 0
    dropped_ttl: int = 0
    dropped_late_spans: int = 0
    late_spans: int = 0


def find_root(spans: Iterable[SpanRecord]) -> SpanRecord | None:
    """The span that closes the turn, only if it is explicitly identifiable as the root.

    That is a span with an empty parent or the remote-parent flag (a trace continued from another
    service), with `agent.turn` spans as fallback. A span whose parent just has not arrived yet
    is NOT a root: it would end the wait while the real root and answer are still to come.
    """
    records = list(spans)
    tops = [r for r in records if not r.parent_id or r.remote_parent]
    pool = tops or [r for r in records if r.is_agent]
    return max(pool, key=lambda r: r.end_ns, default=None)


class TraceBuffer:
    """Groups span records by trace with limits on traces, bytes (total and per trace) and age.

    A trace is ready when it has a root and `settle_s` passed without news, or when it was idle
    for `idle_timeout_s`. When a limit is hit, the least recently updated trace is dropped and
    counted; its later spans are dropped too, so it never comes back as a partial turn. Spans of
    a trace already handed out are ignored (counted as late).
    """

    def __init__(self, config: UsageConfig) -> None:
        """Create an empty buffer with the limits of `config`."""
        self._cfg = config
        self._lock = threading.Lock()
        self._traces: OrderedDict[str, TraceState] = OrderedDict()
        self._finished: OrderedDict[str, None] = OrderedDict()
        self._dropped: OrderedDict[str, None] = OrderedDict()
        self._stats = BufferStats()

    def add(self, trace_id: str, record: SpanRecord, now: float) -> None:
        """Add one span record of `trace_id` at monotonic time `now`."""
        with self._lock:
            if trace_id in self._finished:
                self._stats.late_spans += 1
                return
            if trace_id in self._dropped:
                self._stats.dropped_late_spans += 1
                return
            state = self._traces.get(trace_id)
            if state is None:
                state = self._traces[trace_id] = TraceState(trace_id, now, now)
            self._traces.move_to_end(trace_id)
            state.last_update = now
            self._store(state, record)
            self._evict()

    def _store(self, state: TraceState, record: SpanRecord) -> None:
        """Keep `record`; past the per-trace cap its text is dropped and the trace is truncated."""
        if state.nbytes + record.nbytes > self._cfg.buffer_max_trace_bytes:
            state.truncated = True
            record = replace(record, docs=(), llm_answer=None, output_value=None)
        old = state.spans.get(record.span_id)
        if old is not None:
            state.nbytes -= old.nbytes
            self._stats.nbytes -= old.nbytes
        state.spans[record.span_id] = record
        state.nbytes += record.nbytes
        self._stats.nbytes += record.nbytes

    def _evict(self) -> None:
        while self._traces and (
            len(self._traces) > self._cfg.buffer_max_traces
            or self._stats.nbytes > self._cfg.buffer_max_bytes
        ):
            trace_id, state = self._traces.popitem(last=False)
            self._stats.nbytes -= state.nbytes
            self._stats.dropped_capacity += 1
            self._remember(self._dropped, trace_id)

    def pop_ready(self, now: float) -> list[ReadyTrace]:
        """Remove and return the traces ready at `now`; drop the ones past their TTL."""
        ready: list[ReadyTrace] = []
        with self._lock:
            for trace_id, state in list(self._traces.items()):
                quiet = now - state.last_update
                root = find_root(state.spans.values()) if quiet >= self._cfg.settle_s else None
                expired = now - state.first_seen >= self._cfg.buffer_ttl_s
                if root is None and quiet < self._cfg.idle_timeout_s and not expired:
                    continue
                self._release(trace_id, state, self._finished)
                if expired and root is None:
                    self._stats.dropped_ttl += 1
                    self._remember(self._dropped, trace_id)
                else:
                    ready.append(ReadyTrace(state, root))
        return ready

    def drain(self) -> list[ReadyTrace]:
        """Remove and return every trace (shutdown); the ones without a root are incomplete."""
        with self._lock:
            out = [ReadyTrace(s, find_root(s.spans.values())) for s in self._traces.values()]
            for trace_id, state in list(self._traces.items()):
                self._release(trace_id, state, self._finished)
        return out

    def _release(self, trace_id: str, state: TraceState, memory: OrderedDict[str, None]) -> None:
        del self._traces[trace_id]
        self._stats.nbytes -= state.nbytes
        self._remember(memory, trace_id)

    @staticmethod
    def _remember(memory: OrderedDict[str, None], trace_id: str) -> None:
        memory[trace_id] = None
        while len(memory) > _MEMORY:
            memory.popitem(last=False)

    def stats(self) -> BufferStats:
        """Snapshot of the counters and current size."""
        with self._lock:
            return replace(self._stats, traces=len(self._traces))
