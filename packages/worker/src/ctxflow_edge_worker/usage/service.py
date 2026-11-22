"""The `usage` service: ingest spans, wait for traces to complete, score, emit, forget."""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass

from ctxflow_edge_worker.config import UsageConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.usage.buffer import ReadyTrace, TraceBuffer
from ctxflow_edge_worker.usage.evaluate import TurnUsage, evaluate_trace
from ctxflow_edge_worker.usage.extract import RawSpan, extract

__all__ = ["UsageService", "UsageStats"]

_log = logging.getLogger("ctxflow_edge_worker.usage")
_SWEEP_S = 0.5
_LATENCY_WINDOW = 2000


@dataclass(frozen=True, slots=True)
class UsageStats:
    """Counters of the service. `eval_p95_ms` covers the last evaluations."""

    spans_received: int
    buffered_traces: int
    buffered_bytes: int
    evaluated: int
    incomplete: int
    skipped: int
    emit_errors: int
    dropped_capacity: int
    dropped_ttl: int
    late_spans: int
    eval_p95_ms: float


class UsageService:
    """Glue between the receiver, the buffer, the evaluator and the emitter."""

    def __init__(
        self,
        config: UsageConfig,
        emit: Callable[[TurnUsage], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the service; `emit` receives each scored turn, `clock` is monotonic seconds."""
        self._cfg = config
        self._emit = emit
        self._clock = clock
        self._buffer = TraceBuffer(config)
        self._lock = threading.Lock()
        self._spans = self._evaluated = self._incomplete = 0
        self._skipped = self._emit_errors = 0
        self._latency_ms: deque[float] = deque(maxlen=_LATENCY_WINDOW)

    def ingest(self, spans: Iterable[RawSpan]) -> int:
        """Buffer the relevant part of each span; returns how many spans were taken."""
        now = self._clock()
        count = 0
        for span in spans:
            self._buffer.add(span.trace_id, extract(span), now)
            count += 1
        with self._lock:
            self._spans += count
        return count

    def sweep(self) -> int:
        """Score and emit the traces that are ready now; returns how many were processed."""
        ready = self._buffer.pop_ready(self._clock())
        self._process(ready)
        return len(ready)

    def flush(self) -> int:
        """Score and emit everything still buffered (shutdown)."""
        ready = self._buffer.drain()
        self._process(ready)
        return len(ready)

    def _process(self, ready: list[ReadyTrace]) -> None:
        for item in ready:
            started = time.perf_counter()
            usage = evaluate_trace(item, self._cfg.threshold)
            elapsed_ms = (time.perf_counter() - started) * 1000
            failed = False
            if usage is not None:
                try:
                    self._emit(usage)
                except Exception as exc:
                    failed = True
                    _log.error("emit failed", extra=log_fields(error=type(exc).__name__))
            with self._lock:
                if usage is None:
                    self._skipped += 1
                elif failed:
                    self._emit_errors += 1
                else:
                    self._evaluated += 1
                    self._incomplete += 0 if usage.complete else 1
                    self._latency_ms.append(elapsed_ms)

    def run(self, stop: threading.Event, stats_interval_s: float) -> None:
        """Sweep until `stop` is set, logging stats every `stats_interval_s`; then flush."""
        next_stats = time.monotonic() + stats_interval_s
        while not stop.wait(_SWEEP_S):
            self.sweep()
            if time.monotonic() >= next_stats:
                next_stats += stats_interval_s
                _log.info("stats", extra=log_fields(**asdict(self.stats())))
        self.flush()
        _log.info("stopped", extra=log_fields(**asdict(self.stats())))

    def stats(self) -> UsageStats:
        """Snapshot of the counters."""
        buf = self._buffer.stats()
        with self._lock:
            lat = sorted(self._latency_ms)
            p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else 0.0
            return UsageStats(
                self._spans, buf.traces, buf.nbytes, self._evaluated, self._incomplete,
                self._skipped, self._emit_errors, buf.dropped_capacity, buf.dropped_ttl,
                buf.late_spans, round(p95, 3),
            )  # fmt: skip
