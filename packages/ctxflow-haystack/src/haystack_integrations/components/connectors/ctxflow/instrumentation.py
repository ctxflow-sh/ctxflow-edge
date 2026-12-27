"""Turn the ctxflow tracer on: `instrument_haystack` and the `ctxflow-instrument` entry point."""

from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Collection

import ctxflow_otel
from ctxflow_otel.instrumentors import is_disabled
from haystack.tracing.tracer import disable_tracing, enable_tracing, is_tracing_enabled
from haystack.tracing.tracer import tracer as haystack_tracer
from haystack_integrations.components.connectors.ctxflow.components import instrument_components
from haystack_integrations.components.connectors.ctxflow.tracer import CtxflowTracer
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

__all__ = ["HaystackInstrumentor", "instrument_haystack"]

_log = logging.getLogger(__name__)
_NAME = "haystack"  # the name that opts out in OTEL_PYTHON_DISABLED_INSTRUMENTATIONS
_OPENINFERENCE = "openinference.instrumentation.haystack"
_lock = threading.Lock()
_tracer: CtxflowTracer | None = None
_openinference_warned = threading.Event()


def instrument_haystack(*, content: bool | None = None) -> bool:
    """Send what Haystack does to ctxflow, with the SDK that the `OTEL_*` variables configure.

    `content`: whether text (prompts, answers, tool data) is sent; None follows
    `HAYSTACK_CONTENT_TRACING_ENABLED`, on if unset. A second call keeps the first
    configuration, but `content=False` always turns text off.
    Returns False if `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` names `haystack`.
    """
    if is_disabled(_NAME):
        return False
    # `init()` raises with the SDK disabled: there is no provider to install.
    if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() != "true":
        try:
            ctxflow_otel.init()
        except Exception:
            _log.warning("ctxflow: the SDK did not start", exc_info=True)
    _enable(content)
    return True


def _enable(content: bool | None) -> None:
    """Make the ctxflow tracer the one of Haystack."""
    global _tracer  # noqa: PLW0603 - one tracer per process, as Haystack has
    with _lock:
        if _tracer is None:
            _tracer = CtxflowTracer(content)
        elif content is False:  # off wins, whoever instrumented first
            _tracer.explicit_content = False
        elif content and not _tracer.content:
            _log.warning("ctxflow: content is off and stays off; `content=True` is ignored")
        active = haystack_tracer.actual_tracer
        if is_tracing_enabled() and not isinstance(active, CtxflowTracer):
            _log.warning("ctxflow: replacing the Haystack tracer %s", type(active).__name__)
        enable_tracing(_tracer)
    instrument_components()
    _warn_openinference()


def _warn_openinference() -> None:
    """Warn once if OpenInference also traces Haystack: every span would be double."""
    cls = getattr(sys.modules.get(_OPENINFERENCE), "HaystackInstrumentor", None)
    if _openinference_warned.is_set() or not isinstance(cls, type):
        return
    if issubclass(cls, BaseInstrumentor) and cls().is_instrumented_by_opentelemetry:
        _openinference_warned.set()
        _log.warning(
            "ctxflow: %s is also active, so every span is double. Remove one of the two",
            _OPENINFERENCE,
        )


class HaystackInstrumentor(BaseInstrumentor):
    """The `opentelemetry_instrumentor` entry point `haystack`.

    It only sets the Haystack tracer: who runs it has configured the OpenTelemetry SDK."""

    def instrumentation_dependencies(self) -> Collection[str]:
        """None: the package requires Haystack itself."""
        return ()

    def _instrument(self, **kwargs: object) -> None:
        if not is_disabled(_NAME):
            _enable(None)

    def _uninstrument(self, **kwargs: object) -> None:
        if isinstance(haystack_tracer.actual_tracer, CtxflowTracer):
            disable_tracing()
