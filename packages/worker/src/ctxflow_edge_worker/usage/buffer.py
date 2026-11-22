"""Bounded in-memory buffer of the traces being assembled. Thread safe."""

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Final

from ctxflow_edge_worker.config import UsageConfig
from ctxflow_edge_worker.usage.extract import Identity, SpanRecord

__all__ = ["BufferStats", "ReadyTrace", "TraceBuffer", "TraceState"]

_FINISHED_MEMORY: Final = 10_000
_NO_IDENTITY: Final = Identity()


@dataclass(slots=True)
class TraceState:
    """Records of one trace and the clocks that decide when it is ready."""

    trace_id: str
    first_seen: float
    last_update: float
    records: list[SpanRecord] = field(default_factory=list)
    root: SpanRecord | None = None
    root_seen_at: float | None = None
    nbytes: int = 0


@dataclass(frozen=True, slots=True)
class ReadyTrace:
    """A trace taken out of the buffer; `complete` means its root span ended."""

    state: TraceState
    complete: bool


@dataclass(slots=True)
class BufferStats:
    """Counters of the buffer (monotonic) and its current size."""

    traces: int = 0
    nbytes: int = 0
    dropped_capacity: int = 0
    dropped_ttl: int = 0
    late_spans: int = 0


class TraceBuffer:
    """Groups span records by trace with limits on traces, bytes and age.

    A trace is ready when its root ended and `settle_s` passed without news (complete), or when
    it was idle for `idle_timeout_s` (incomplete). When a limit is hit, the oldest trace is
    dropped and counted. Spans of a trace already handed out are ignored (counted as late).
    """

    def __init__(self, config: UsageConfig) -> None:
        """Create an empty buffer with the limits of `config`."""
        self._cfg = config
        self._lock = threading.Lock()
        self._traces: OrderedDict[str, TraceState] = OrderedDict()
        self._finished: OrderedDict[str, None] = OrderedDict()
        self._stats = BufferStats()

    def add(self, trace_id: str, record: SpanRecord, now: float) -> None:
        """Add one span record of `trace_id` at monotonic time `now`."""
        with self._lock:
            if trace_id in self._finished:
                self._stats.late_spans += 1
                return
            state = self._traces.get(trace_id)
            if state is None:
                state = self._traces[trace_id] = TraceState(trace_id, now, now)
            state.last_update = now
            if not record.parent_id:
                state.root, state.root_seen_at = record, now
            if record.answer or record.docs or record.identity != _NO_IDENTITY:
                state.records.append(record)
                state.nbytes += record.nbytes
                self._stats.nbytes += record.nbytes
            self._evict()

    def _evict(self) -> None:
        while self._traces and (
            len(self._traces) > self._cfg.buffer_max_traces
            or self._stats.nbytes > self._cfg.buffer_max_bytes
        ):
            _, state = self._traces.popitem(last=False)
            self._stats.nbytes -= state.nbytes
            self._stats.dropped_capacity += 1

    def pop_ready(self, now: float) -> list[ReadyTrace]:
        """Remove and return the traces ready at `now`; drop the ones past their TTL."""
        ready: list[ReadyTrace] = []
        with self._lock:
            for trace_id, state in list(self._traces.items()):
                complete = (
                    state.root_seen_at is not None and now - state.last_update >= self._cfg.settle_s
                )
                idle = now - state.last_update >= self._cfg.idle_timeout_s
                expired = now - state.first_seen >= self._cfg.buffer_ttl_s
                if not (complete or idle or expired):
                    continue
                self._release(trace_id, state)
                if expired and not complete:
                    self._stats.dropped_ttl += 1
                else:
                    ready.append(ReadyTrace(state, complete))
        return ready

    def drain(self) -> list[ReadyTrace]:
        """Remove and return every trace (shutdown); the ones without a root are incomplete."""
        with self._lock:
            out = [ReadyTrace(s, s.root is not None) for s in self._traces.values()]
            for trace_id, state in list(self._traces.items()):
                self._release(trace_id, state)
        return out

    def _release(self, trace_id: str, state: TraceState) -> None:
        del self._traces[trace_id]
        self._stats.nbytes -= state.nbytes
        self._finished[trace_id] = None
        while len(self._finished) > _FINISHED_MEMORY:
            self._finished.popitem(last=False)

    def stats(self) -> BufferStats:
        """Snapshot of the counters and current size."""
        with self._lock:
            return BufferStats(
                len(self._traces),
                self._stats.nbytes,
                self._stats.dropped_capacity,
                self._stats.dropped_ttl,
                self._stats.late_spans,
            )
