"""Emit observer events as OTLP spans, with delivery that is checked, not assumed.

The observer owns its export path instead of using a batch processor: a batch processor reports
success from `force_flush` even when the export failed and silently drops spans when its queue is
full. Events come from the SQLite outbox (see `state.py`); `send` turns one batch into spans (the
sampler is ALWAYS_ON, whatever `OTEL_TRACES_SAMPLER` says), checks that every event became a span,
hands them to the custody exporter and checks the result. The caller removes the batch from the
outbox only after `send` returned. A failure raises `ExportError`.

Event ids. `event_id(kind, index, chunk_id, op, since, old fingerprint, new fingerprint)` is the
idempotency key. A poll re-emitted after a failure has the same fields; a later delete or insert of
the same chunk and version has another `since`. Fingerprints are hashed, never sent. A batch that
was exported but not yet acknowledged is sent again, with the same ids.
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
    OBSERVE_SIZE,
    OBSERVE_SOURCE,
    OBSERVE_VERSION,
    SOURCE_ID,
    SOURCE_VERSION_SPAN,
    IndexOp,
)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import Tracer

__all__ = [
    "ExportError",
    "IndexEvent",
    "ObserveEmitter",
    "PollContext",
    "SourceEvent",
    "event_id",
    "make_emitter",
    "rfc3339",
    "source_event",
]

from ctxflow_edge_worker.observe.state import Queued, Scalar

BATCH_SIZE: Final = 512
# Explicit limits, so `OTEL_ATTRIBUTE_*` and `OTEL_SPAN_*` variables cannot truncate an event.
_LIMITS: Final = SpanLimits(max_span_attributes=128, max_span_attribute_length=4096)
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
class SourceEvent:
    """One document event: what changed, what the store said, and its idempotency key.

    `native` holds registered attributes the observer read (etag, last_modified, size, and the
    sha256 `ctxflow.source_hash` at N2) as strings; the size goes out as an integer.
    """

    source_id: str
    op: IndexOp
    version: str
    native: Mapping[str, str]
    event: str


@dataclass(frozen=True, slots=True)
class PollContext:
    """What every event of one poll of one observed system has in common."""

    name: str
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


def _queued(ctx: PollContext, attrs: dict[str, Scalar]) -> Queued:
    """Add what every observer event shares (level, times, adapter, baseline) and fix its start."""
    attrs[OBSERVE_LEVEL] = ctx.level
    attrs[OBSERVE_OBSERVED_AT] = rfc3339(ctx.observed_at)
    attrs[OBSERVE_POLL_INTERVAL_S] = ctx.poll_interval_s
    attrs[OBSERVE_CONFIG_VERSION] = ctx.config_version
    if ctx.since is not None:
        attrs[OBSERVE_SINCE] = ctx.since
    if ctx.resync:
        attrs[OBSERVE_RESYNC] = True
    return Queued(int(ctx.observed_at.timestamp() * 1_000_000_000), attrs)


def index_event(ctx: PollContext, event: IndexEvent) -> Queued:
    """The `index.change` span of one event as data, fixed when it is written to the outbox.

    `c1` keys are registered C1 keys (the adapter schema guarantees it).
    """
    return _queued(
        ctx,
        {
            **event.c1,
            OBSERVE_INDEX: ctx.name,
            OBSERVE_CHUNK_ID: event.chunk_id,
            OBSERVE_OP: event.op.value,
            OBSERVE_VERSION: event.version,
            OBSERVE_EVENT_ID: event.event,
        },
    )


def source_event(ctx: PollContext, event: SourceEvent) -> Queued:
    """The `source.version` span of one document event, as data."""
    attrs: dict[str, Scalar] = {
        **{k: int(v) if k == OBSERVE_SIZE else v for k, v in event.native.items()},
        OBSERVE_SOURCE: ctx.name,
        SOURCE_ID: event.source_id,
        OBSERVE_OP: event.op.value,
        OBSERVE_VERSION: event.version,
        OBSERVE_EVENT_ID: event.event,
    }
    return _queued(ctx, attrs)


class ObserveEmitter:
    """Exports batches of events as root spans and checks the result."""

    def __init__(self, exporter: SpanExporter) -> None:
        """Export through `exporter`, which must apply the custody."""
        self._exporter = exporter
        self._collector = _Collector()
        service = os.environ.get("OTEL_SERVICE_NAME", "ctxflow-edge-worker")
        provider = TracerProvider(
            sampler=ALWAYS_ON,
            span_limits=_LIMITS,
            resource=Resource.create({"service.name": service}),
        )
        provider.add_span_processor(self._collector)
        self._tracer: Tracer = provider.get_tracer("ctxflow.edge.observe")

    def send(self, events: Sequence[Queued]) -> None:
        """Export `events` as one batch. Raises `ExportError` unless the exporter took all."""
        self._collector.spans = []
        for event in events:
            name = SOURCE_VERSION_SPAN if OBSERVE_SOURCE in event.attrs else INDEX_CHANGE_SPAN
            span = self._tracer.start_span(
                name, attributes=dict(event.attrs), start_time=event.start_ns
            )
            span.end()
        spans = self._collector.spans
        self._collector.spans = []
        if len(spans) != len(events):
            raise ExportError(f"{len(events)} events made {len(spans)} spans")
        if any(
            dict(s.attributes or {}) != dict(e.attrs) for s, e in zip(spans, events, strict=True)
        ):
            raise ExportError("a span lost or changed attributes (attribute limits?)")
        if self._exporter.export(spans) is not SpanExportResult.SUCCESS:
            raise ExportError(f"exporter did not take {len(spans)} spans")

    def shutdown(self) -> None:
        """Release the exporter."""
        self._exporter.shutdown()


def make_emitter() -> ObserveEmitter:
    """Emitter over the OTLP exporter (`OTEL_EXPORTER_OTLP_*`), custody on (`CTXFLOW_HMAC_KEY`)."""
    key = os.environ.get("CTXFLOW_HMAC_KEY") or None
    exporter = CustodySpanExporter(OTLPSpanExporter(), key.encode() if key else None)
    return ObserveEmitter(exporter)
