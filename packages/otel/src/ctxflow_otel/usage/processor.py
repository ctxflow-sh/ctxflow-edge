"""`UsageProcessor`: score each turn in the process, from the text the spans still hold.

It sees every finished span before the custody exporter (if any) removes its content. `on_end` only
queues the span; a worker thread keeps compact records per trace (never the span) until the local
root of the turn ends, compares the answer with the retrieved items (`lexical-overlap-v1`) and
emits one `ctxflow.usage` span with ids and scores, never text. The app thread (an asyncio loop,
for example) never scores.

A local root is a span without parent or with a remote parent; each one closes its own subtree, so
a process that serves several calls of one remote trace scores each call apart. A remote-parent
root that is a tool call (an MCP tool server) is not a turn and is not scored. A turn that
retrieves in another process is scored from the result of a retrieval tool the agent calls (see
`extract`); the server process has no answer and scores nothing.
"""

import logging
import os
import queue
import threading
import time
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from importlib.metadata import version
from typing import Final

from ctxflow_semconv import USAGE_SPAN_NAME
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.trace import Tracer

from ctxflow_otel.text import Hashing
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
_QUEUE: Final = 10_000  # finished spans waiting for the worker thread
_MEMORY: Final = 10_000  # ids of evicted traces remembered
_STOP: Final = object()
_processors: "weakref.WeakSet[UsageProcessor]" = weakref.WeakSet()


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


def _is_turn(root: SpanRecord) -> bool:
    """False for a tool call served for a remote caller (an MCP tool server): not a turn."""
    return not (root.remote_parent and root.is_tool)


class UsageProcessor(SpanProcessor):
    """Span processor that emits the `ctxflow.usage` span of each finished turn.

    `threshold` is the score at or above which an item counts as used. `provider` is where the
    usage span is created (default: the global provider, resolved when it is needed).
    `retrieval_tools` are tool names whose result lists retrieved items (as does the
    `ctxflow.retrieval.tool` attribute). With `custody` (`CTXFLOW_CUSTODY=on`) `hmac_key`
    pseudonymizes the chunk ids of the usage span and without it nothing is emitted (ids leave only
    keyed); without custody (ADR-014) the ids leave as stored and no key is needed.

    Memory is bounded: at most 1000 traces, 64 MiB in total and 8 MiB per trace are held, for at
    most 5 minutes, and 10,000 spans wait in the queue (spans past that are dropped and counted).
    Past the per-trace limit the text of later spans is dropped and the turn is marked incomplete.
    An evicted trace is remembered (10,000 ids) and never scored: the rest of its spans are
    ignored, so it cannot come back as a partial turn.
    """

    def __init__(
        self,
        threshold: float = DEFAULT_THRESHOLD,
        provider: TracerProvider | None = None,
        retrieval_tools: frozenset[str] = frozenset(),
        hmac_key: bytes | None = None,
        *,
        custody: bool = True,
    ) -> None:
        """Create the processor (see the class)."""
        self._hashing = Hashing(hmac_key or None, custody)
        self._threshold = threshold
        self._provider = provider
        self._retrieval_tools = retrieval_tools
        self._version = version("ctxflow-otel")
        self._warned = False
        self._dropped = 0
        self.reset()
        _processors.add(self)

    def reset(self) -> None:
        """Fresh lock, queue, buffers and thread slot (also in a forked child: see below)."""
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._lost_lock = threading.Lock()
        self._lost: OrderedDict[str, None] = OrderedDict()  # traces that lost a span in the queue
        self._traces: OrderedDict[str, _Trace] = OrderedDict()
        self._evicted: OrderedDict[str, None] = OrderedDict()
        self._nbytes = 0
        self._queue: queue.Queue[object] = queue.Queue(_QUEUE)
        self._thread: threading.Thread | None = None

    def _tracer(self) -> Tracer:
        return (self._provider or trace.get_tracer_provider()).get_tracer(
            "ctxflow_otel.usage", self._version
        )

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """Nothing to do at start."""

    def on_end(self, span: ReadableSpan) -> None:
        """Queue the finished span for the worker thread. Never blocks, never raises."""
        if span.name == USAGE_SPAN_NAME:
            return
        self._ensure_thread()
        try:
            self._queue.put_nowait(span)
        except queue.Full:
            self._dropped += 1
            self._warn_once("the usage queue is full: spans are dropped and their turns not scored")
            context = span.get_span_context()
            if context is not None:  # a trace that lost a span is never scored
                with self._lost_lock:  # its own lock: the app thread never waits for the worker
                    self._lost[f"{context.trace_id:032x}"] = None
                    while len(self._lost) > _MEMORY:
                        self._lost.popitem(last=False)

    def _ensure_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._start_lock:  # also after a fork: the child has no thread
            if self._thread is None or not self._thread.is_alive():
                thread = threading.Thread(target=self._run, name="ctxflow-usage", daemon=True)
                thread.start()
                self._thread = thread

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                if isinstance(item, ReadableSpan):
                    self._record(item)
            except Exception as exc:
                self._warn_once(f"usage evaluation failed on a turn ({type(exc).__name__})")
            finally:
                self._queue.task_done()

    def _warn_once(self, message: str) -> None:
        if not self._warned:
            self._warned = True
            _log.warning("%s (logged once)", message)

    def _record(self, span: ReadableSpan) -> None:
        raw = from_readable(span)
        if raw is None:
            return
        record = extract(raw, True, self._retrieval_tools)
        turn = self._add(raw.trace_id, record)
        if turn is None or not _is_turn(record) or not self._hashing.exports:
            return
        usage = evaluate_records(raw.trace_id, turn[0], record, self._threshold, turn[1])
        if usage is not None and (usage.expected_retrievals or usage.items):
            emit_usage(self._tracer(), usage, self._hashing)  # a turn that retrieved something

    def _add(self, trace_id: str, record: SpanRecord) -> tuple[list[SpanRecord], bool] | None:
        """Keep `record`; when it is a local root, take its subtree out and return it."""
        is_root = not record.parent_id or record.remote_parent
        now = time.monotonic()
        with self._lock:
            with self._lost_lock:
                lost = trace_id in self._lost
            if lost or trace_id in self._evicted:
                return None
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
            self._remember_evicted(oldest_id)

    def _remember_evicted(self, trace_id: str) -> None:
        """Never score `trace_id` (caller holds the lock): bounded memory of 10,000 ids."""
        self._evicted[trace_id] = None
        while len(self._evicted) > _MEMORY:
            self._evicted.popitem(last=False)

    def shutdown(self) -> None:
        """Score what is queued, stop the thread and drop what is buffered."""
        self.force_flush()
        if self._thread is not None:
            self._queue.put(_STOP)
            self._thread.join(timeout=5)
        with self._lock:
            self._traces.clear()
            self._nbytes = 0

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Wait until the queued spans are scored (and their usage spans emitted)."""
        deadline = time.monotonic() + timeout_millis / 1000
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.005)
        return not self._queue.unfinished_tasks


def _after_fork_in_child() -> None:
    """A forked child starts with no thread and none of its parent's locks or queued work."""
    for processor in list(_processors):
        processor.reset()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)
