"""Emit observer events as OTLP spans, with delivery that is checked, not assumed.

The observer owns its export path instead of using a batch processor: a batch processor reports
success from `force_flush` even when the export failed and silently drops spans when its queue is
full. Here spans are collected, handed to the custody exporter in bounded batches (the poll waits
for each one: backpressure) and every batch result is checked. One failed batch raises
`ExportError`, and the runner then does not commit its state.

Event ids. `event_id(kind, index, chunk_id, op, since, old fingerprint, new fingerprint)` is the
idempotency key. A poll re-emitted after a failure has the same fields; a later delete or insert of
the same chunk and version has another `since`. Fingerprints are hashed, never sent.
"""

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from ctxflow_otel import CustodySpanExporter
from ctxflow_semconv import (
    INDEX_CHANGE_SPAN,
    OBSERVE_CHUNK_ID,
    OBSERVE_CONFIG_VERSION,
    OBSERVE_EVENT_ID,
    OBSERVE_INDEX,
    OBSERVE_LEVEL,
    OBSERVE_OBSERVED_AT,
    OBSERVE_OP,
    OBSERVE_POLL_INTERVAL_S,
    OBSERVE_RESYNC,
    OBSERVE_SINCE,
    OBSERVE_VERSION,
    IndexOp,
)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Tracer
from opentelemetry.util.types import AttributeValue

__all__ = [
    "ExportError",
    "IndexEvent",
    "ObserveEmitter",
    "PollContext",
    "event_id",
    "make_emitter",
    "rfc3339",
]

BATCH_SIZE: Final = 512
_SEPARATOR: Final = "\x1f"


class ExportError(RuntimeError):
    """The exporter did not take a batch of spans."""


def rfc3339(moment: datetime) -> str:
    """UTC RFC 3339 with microseconds, the format of `ctxflow.observe.observed_at`."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def event_id(*fields: str) -> str:
    """Idempotency key of one event: sha256 of its fields (see the module docstring)."""
    return hashlib.sha256(_SEPARATOR.join(fields).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class IndexEvent:
    """One chunk event: what changed, what the chunk said, and its idempotency key."""

    chunk_id: str
    op: IndexOp
    version: str
    c1: Mapping[str, str]
    event: str


@dataclass(frozen=True, slots=True)
class PollContext:
    """What every event of one poll of one observed system has in common."""

    index: str
    level: str
    observed_at: datetime
    since: str | None
    poll_interval_s: float
    config_version: str
    resync: bool
    started_at: str


class _Collector(SpanProcessor):
    """Keeps finished spans until the emitter exports them."""

    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []

    def on_end(self, span: ReadableSpan) -> None:
        self.spans.append(span)


class ObserveEmitter:
    """Turns observed changes into root spans and exports them in checked batches."""

    def __init__(self, exporter: SpanExporter, batch_size: int = BATCH_SIZE) -> None:
        """Export through `exporter` (it must apply the custody) in batches of `batch_size`."""
        self._exporter = exporter
        self._batch_size = batch_size
        self._collector = _Collector()
        provider = TracerProvider(
            resource=Resource.create(
                {"service.name": os.environ.get("OTEL_SERVICE_NAME", "ctxflow-edge-worker")}
            )
        )
        provider.add_span_processor(self._collector)
        self._tracer: Tracer = provider.get_tracer("ctxflow.edge.observe")

    def index_change(self, ctx: PollContext, event: IndexEvent) -> None:
        """One `index.change` span. `c1` keys are registered C1 keys (the schema guarantees it)."""
        attrs: dict[str, AttributeValue] = {
            **event.c1,
            OBSERVE_INDEX: ctx.index,
            OBSERVE_CHUNK_ID: event.chunk_id,
            OBSERVE_OP: event.op.value,
            OBSERVE_VERSION: event.version,
            OBSERVE_LEVEL: ctx.level,
            OBSERVE_OBSERVED_AT: rfc3339(ctx.observed_at),
            OBSERVE_POLL_INTERVAL_S: ctx.poll_interval_s,
            OBSERVE_CONFIG_VERSION: ctx.config_version,
            OBSERVE_EVENT_ID: event.event,
        }
        if ctx.since is not None:
            attrs[OBSERVE_SINCE] = ctx.since
        if ctx.resync:
            attrs[OBSERVE_RESYNC] = True
        span = self._tracer.start_span(
            INDEX_CHANGE_SPAN,
            attributes=attrs,
            start_time=int(ctx.observed_at.timestamp() * 1_000_000_000),
        )
        span.end()
        if len(self._collector.spans) >= self._batch_size:
            self.flush()

    def flush(self) -> None:
        """Export what is collected. Raises `ExportError` if the exporter did not take it."""
        pending: Sequence[ReadableSpan] = self._collector.spans
        self._collector.spans = []
        if pending and self._exporter.export(pending) is not SpanExportResult.SUCCESS:
            raise ExportError(f"exporter did not take {len(pending)} spans")

    def discard(self) -> None:
        """Forget collected spans (a poll was abandoned; the next poll re-emits them)."""
        self._collector.spans = []

    def shutdown(self) -> None:
        """Release the exporter."""
        self._exporter.shutdown()


def make_emitter() -> ObserveEmitter:
    """Emitter over the OTLP exporter (`OTEL_EXPORTER_OTLP_*`), custody on (`CTXFLOW_HMAC_KEY`)."""
    key = os.environ.get("CTXFLOW_HMAC_KEY") or None
    exporter = CustodySpanExporter(OTLPSpanExporter(), key.encode() if key else None)
    return ObserveEmitter(exporter)
