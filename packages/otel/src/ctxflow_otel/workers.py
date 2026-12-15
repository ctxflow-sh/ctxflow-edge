"""Spans made in worker processes (`multiprocessing` pools, `ProcessPoolExecutor`).

A worker process has no exporter of its own unless something builds one, and it can die before a
batch exporter flushes: pools terminate their workers after the last task. This module is what the
ingestion extras call inside a worker:

- A process started with `spawn` or `forkserver` starts from scratch: `ensure_worker_sdk` runs
  `ctxflow_otel.init()` there, from the environment it inherited (the same `OTEL_*` and `CTXFLOW_*`
  variables as the parent), with an exporter that sends each span when it ends (nothing is queued).
- A process started with `fork` inherits the SDK of the parent (the SDK restarts the exporter thread
  of its batch processor). `flush` sends the queued spans at the end of each task, and once more
  when the worker exits normally.
- `parent_carrier` / the `carrier` of `ensure_worker_sdk` pass the trace context of the run span to
  a worker that gets no context from the library.
"""

import atexit
import logging
import multiprocessing
import multiprocessing.util
import os
import threading
from collections.abc import Mapping
from contextvars import Token
from dataclasses import dataclass

from opentelemetry import context, propagate, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Span

import ctxflow_otel
from ctxflow_otel.distro import use_synchronous_export
from ctxflow_otel.export import bound_worker_export

__all__ = ["ensure_worker_sdk", "flush", "parent_carrier"]

_FLUSH_TIMEOUT_MS = 10_000

_log = logging.getLogger(__name__)
_lock = threading.Lock()


@dataclass(slots=True)
class _Worker:
    """What this process did as a worker."""

    ready_pid: int | None = None  # the process that went through `ensure_worker_sdk`
    attached: Token[Context] | None = None  # the parent context attached in it


_worker = _Worker()


def parent_carrier(span: Span | None = None) -> dict[str, str]:
    """The trace context (and baggage) of `span`, or of the current context, as a carrier."""
    carrier: dict[str, str] = {}
    ctx: Context | None = trace.set_span_in_context(span) if span is not None else None
    propagate.inject(carrier, context=ctx)
    return carrier


def ensure_worker_sdk(carrier: Mapping[str, str] | None = None) -> None:
    """In a worker process: have the SDK running and make `carrier` the parent of its spans.

    A no-op outside a `multiprocessing` child, and when `carrier` is empty (the parent has no
    ctxflow SDK or no trace context: nothing would join). The worker's export is bounded: after
    one failed export (collector down) its spans are dropped, so it never slows the work.
    Never raises: a worker that cannot start the SDK still does its work, without spans. The
    context is attached to the calling thread for good (a pool worker runs its tasks in its
    main thread).
    """
    if multiprocessing.parent_process() is None or not carrier:
        return
    with _lock:
        pid = os.getpid()
        if _worker.ready_pid != pid:
            try:
                use_synchronous_export()  # used only if this process has to build the SDK
                bound_worker_export()
                ctxflow_otel.init()
            except Exception as exc:
                _log.warning("ctxflow: the SDK did not start in a worker process (%s)", exc)
                return
            _worker.ready_pid, _worker.attached = pid, None
            atexit.register(flush)
            multiprocessing.util.Finalize(None, flush, exitpriority=0)
        if carrier:
            if _worker.attached is not None:
                context.detach(_worker.attached)
            _worker.attached = context.attach(propagate.extract(carrier))


def flush() -> None:
    """Export what the batch processor of this worker still holds. A no-op outside a worker."""
    if _worker.ready_pid != os.getpid():
        return
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.force_flush(_FLUSH_TIMEOUT_MS)
