"""The `usage` service: ingest spans, wait for traces to complete, score, emit, forget."""

import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass

from ctxflow_semconv import USAGE_SPAN_NAME

from ctxflow_edge_worker.config import UsageConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.usage.buffer import ReadyTrace, TraceBuffer
from ctxflow_edge_worker.usage.evaluate import (
    NotEvaluated,
    TurnUsage,
    evaluate_trace,
    not_evaluated_no_text,
)
from ctxflow_edge_worker.usage.extract import RawSpan, extract

__all__ = ["UsageService", "UsageStats"]

_log = logging.getLogger("ctxflow_edge_worker.usage")
_SWEEP_S = 0.5
_SCORED_MEMORY = 10_000
_LATENCY_WINDOW = 2000
_STRIPPED_WARN_PERIOD_S = 300.0
_STRIPPED_WARNING = (
    "spans arrive without text (CTXFLOW_CUSTODY=on in the SDK?): set CTXFLOW_CUSTODY=collector "
    "(or leave the default, off) in the app when it exports to your ctxflow collector with the "
    "worker route; usage is not evaluated until then"
)


@dataclass(frozen=True, slots=True)
class UsageStats:
    """Counters of the service. `eval_p95_ms` covers the last evaluations."""

    spans_received: int
    buffered_traces: int
    buffered_bytes: int
    evaluated: int
    incomplete: int
    skipped: int
    not_evaluated: int
    errors: int
    ignored_spans: int
    identity_dropped: int
    content_stripped: int
    dropped_capacity: int
    dropped_ttl: int
    dropped_late_spans: int
    late_spans: int
    eval_p95_ms: float
    sweeper_age_s: float


class UsageService:
    """Glue between the receiver, the buffer, the evaluator and the emitter."""

    def __init__(
        self,
        config: UsageConfig,
        emit: Callable[[TurnUsage], None],
        emit_not_evaluated: Callable[[NotEvaluated], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the service.

        `emit` receives each scored turn, `emit_not_evaluated` each turn without text, `clock` is
        monotonic seconds.
        """
        self._cfg = config
        self._emit = emit
        self._emit_not_evaluated = emit_not_evaluated
        self._clock = clock
        self._buffer = TraceBuffer(config)
        self._scored_by_sdk: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()
        self._spans = self._evaluated = self._incomplete = 0
        self._not_evaluated = 0
        self._skipped = self._errors = self._ignored = self._identity_dropped = 0
        self._stripped = 0
        self._last_stripped_warn: float | None = None
        self._last_sweep = time.monotonic()
        self._latency_ms: deque[float] = deque(maxlen=_LATENCY_WINDOW)

    def ingest(self, spans: Iterable[RawSpan]) -> int:
        """Buffer the relevant part of each span; returns how many spans were taken."""
        now = self._clock()
        count = 0
        ignored = dropped = stripped = 0
        for span in spans:
            if span.name == USAGE_SPAN_NAME:  # already scored (by the SDK or by us): never again
                ignored += 1
                self._remember_scored(span.trace_id)
                continue
            record = extract(span)
            dropped += record.identity_dropped
            stripped += record.content_stripped
            self._buffer.add(span.trace_id, record, now)
            count += 1
        with self._lock:
            self._spans += count
            self._ignored += ignored
            self._identity_dropped += dropped
            self._stripped += stripped
            warn = stripped > 0 and (
                self._last_stripped_warn is None
                or now - self._last_stripped_warn >= _STRIPPED_WARN_PERIOD_S
            )
            if warn:
                self._last_stripped_warn = now
        if warn:
            _log.warning(_STRIPPED_WARNING)
        return count

    def _remember_scored(self, trace_id: str) -> None:
        """Note a trace that carries a usage span; the SDK scored it (best effort, bounded)."""
        with self._lock:
            self._scored_by_sdk[trace_id] = None
            while len(self._scored_by_sdk) > _SCORED_MEMORY:
                self._scored_by_sdk.popitem(last=False)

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
            try:
                self._score_and_emit(item)
            except Exception as exc:
                _log.error("trace failed", extra=log_fields(error=type(exc).__name__))
                with self._lock:
                    self._errors += 1

    def _score_and_emit(self, item: ReadyTrace) -> None:
        with self._lock:
            if item.state.trace_id in self._scored_by_sdk:
                self._skipped += 1
                return
        started = time.perf_counter()
        usage = evaluate_trace(item, self._cfg.threshold)
        elapsed_ms = (time.perf_counter() - started) * 1000
        no_text = not_evaluated_no_text(item, usage)
        if no_text is not None:
            self._emit_not_evaluated(no_text)
        elif usage is not None:
            self._emit(usage)
        with self._lock:
            if no_text is not None:
                self._not_evaluated += 1
                return
            if usage is None:
                self._skipped += 1
                return
            self._evaluated += 1
            self._incomplete += 0 if usage.complete else 1
            self._latency_ms.append(elapsed_ms)

    def run(self, stop: threading.Event, stats_interval_s: float) -> None:
        """Sweep until `stop` is set, logging stats every `stats_interval_s`; then flush."""
        next_stats = time.monotonic() + stats_interval_s
        while not stop.wait(_SWEEP_S):
            try:
                self.sweep()
            except Exception as exc:
                _log.error("sweep failed", extra=log_fields(error=type(exc).__name__))
            self._last_sweep = time.monotonic()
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
                self._skipped, self._not_evaluated, self._errors, self._ignored,
                self._identity_dropped, self._stripped,
                buf.dropped_capacity,
                buf.dropped_ttl, buf.dropped_late_spans, buf.late_spans, round(p95, 3),
                round(time.monotonic() - self._last_sweep, 1),
            )  # fmt: skip
