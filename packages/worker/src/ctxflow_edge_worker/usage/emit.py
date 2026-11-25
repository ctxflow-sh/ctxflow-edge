"""Emit one `ctxflow.usage` span per turn through the ctxflow-otel pipeline (custody on)."""

import os

import ctxflow_otel
from ctxflow_otel.text import Hashing
from ctxflow_otel.usage.emit import emit_span, emit_usage
from ctxflow_semconv import (
    USAGE_NOT_EVALUATED,
    USAGE_SKIPPED_ITEMS,
    CustodyMode,
    UsageNotEvaluated,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Tracer
from opentelemetry.util.types import AttributeValue

from ctxflow_edge_worker.usage.evaluate import NotEvaluated, TurnUsage

__all__ = ["UsageEmitter", "init_pipeline"]


def init_pipeline() -> TracerProvider:
    """Install the ctxflow SDK pipeline with custody forced on (`OTEL_*` and `CTXFLOW_HMAC_KEY`)."""
    config = ctxflow_otel.Config(
        custody=CustodyMode.ON, hmac_key=os.environ.get("CTXFLOW_HMAC_KEY") or None, usage=False
    )
    return ctxflow_otel.init(config)


class UsageEmitter:
    """Turns a `TurnUsage` into a `ctxflow.usage` span in the turn's trace (child of its root)."""

    def __init__(self, tracer: Tracer) -> None:
        """Use `tracer` (from the provider that has the custody exporter)."""
        self._tracer = tracer

    def emit(self, usage: TurnUsage) -> None:
        """Emit the span. Attributes: ids, scores, used flags, method, threshold, complete."""
        key = os.environ.get("CTXFLOW_HMAC_KEY")
        if key:  # chunk ids leave only as keyed pseudonyms
            emit_usage(self._tracer, usage, Hashing(key.encode("utf-8"), custody=True))

    def emit_not_evaluated(self, turn: NotEvaluated) -> None:
        """Emit a span that says the turn was not evaluated (text removed before the worker).

        No scores and no method: the core counts the turn apart and never as assessed.
        """
        attrs: dict[str, AttributeValue] = {
            USAGE_NOT_EVALUATED: UsageNotEvaluated.NO_TEXT.value,
            USAGE_SKIPPED_ITEMS: turn.skipped_items,
        }
        emit_span(self._tracer, turn, attrs, None)
