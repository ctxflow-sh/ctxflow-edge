"""Emit observer events as OTLP spans through the ctxflow-otel pipeline (custody on)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from ctxflow_semconv import (
    CHUNKS_COUNT,
    INDEX_CHANGE_SPAN,
    OBSERVE_CHUNK_ID,
    OBSERVE_CONFIG_VERSION,
    OBSERVE_INDEX,
    OBSERVE_LEVEL,
    OBSERVE_OBSERVED_AT,
    OBSERVE_OP,
    OBSERVE_POLL_INTERVAL_S,
    OBSERVE_RESYNC,
    OBSERVE_VERSION,
    IndexOp,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Tracer
from opentelemetry.util.types import AttributeValue

__all__ = ["ObserveEmitter", "PollContext", "rfc3339"]

_EXPORT_TIMEOUT_MS = 10_000


def rfc3339(moment: datetime) -> str:
    """UTC RFC 3339 with microseconds, the format of `ctxflow.observe.observed_at`."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class PollContext:
    """What every event of one poll of one observed system has in common."""

    index: str
    level: str
    observed_at: datetime
    poll_interval_s: float
    config_version: str


class ObserveEmitter:
    """Turns observed changes into spans. Spans are root spans: an observer has no trace."""

    def __init__(self, provider: TracerProvider, tracer: Tracer) -> None:
        """Use `tracer` (from `provider`, which has the custody exporter)."""
        self._provider = provider
        self._tracer = tracer

    def index_change(
        self,
        ctx: PollContext,
        *,
        chunk_id: str,
        op: IndexOp,
        version: str,
        c1: Mapping[str, str],
    ) -> None:
        """One `index.change` span. `c1` keys are registered C1 keys (the schema guarantees it)."""
        attrs: dict[str, AttributeValue] = {
            **c1,
            OBSERVE_CHUNK_ID: chunk_id,
            OBSERVE_OP: op.value,
            OBSERVE_VERSION: version,
            **self._common(ctx),
        }
        self._span(attrs, ctx.observed_at)

    def index_resync(self, ctx: PollContext, *, chunks: int) -> None:
        """The baseline marker: an `index.change` span with `resync=true`, no op, no chunk id."""
        attrs: dict[str, AttributeValue] = {
            OBSERVE_RESYNC: True,
            CHUNKS_COUNT: chunks,
            **self._common(ctx),
        }
        self._span(attrs, ctx.observed_at)

    def flush(self) -> bool:
        """Block until the exporter has taken every span. False if it timed out or failed."""
        return self._provider.force_flush(_EXPORT_TIMEOUT_MS)

    @staticmethod
    def _common(ctx: PollContext) -> dict[str, AttributeValue]:
        return {
            OBSERVE_INDEX: ctx.index,
            OBSERVE_LEVEL: ctx.level,
            OBSERVE_OBSERVED_AT: rfc3339(ctx.observed_at),
            OBSERVE_POLL_INTERVAL_S: ctx.poll_interval_s,
            OBSERVE_CONFIG_VERSION: ctx.config_version,
        }

    def _span(self, attrs: dict[str, AttributeValue], observed_at: datetime) -> None:
        span = self._tracer.start_span(
            INDEX_CHANGE_SPAN,
            attributes=attrs,
            start_time=int(observed_at.timestamp() * 1_000_000_000),
        )
        span.end()
