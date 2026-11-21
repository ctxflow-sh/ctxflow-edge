"""ctxflow OpenTelemetry distribution for Python."""

import threading
from importlib.metadata import version

from opentelemetry import propagate, trace
from opentelemetry.baggage.propagation import W3CBaggagePropagator
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagators.composite import CompositePropagator
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from ctxflow_otel.config import Config
from ctxflow_otel.identity import IdentityProcessor

__all__ = ["Config", "IdentityProcessor", "add_processors", "init"]

DISTRO_NAME = "ctxflow-otel"

_lock = threading.Lock()
_provider: TracerProvider | None = None


def add_processors(provider: TracerProvider, config: Config | None = None) -> None:
    """Add the ctxflow span processors to an existing `TracerProvider` ("processors only")."""
    del config  # reserved: the custody processor (T4) will read it
    provider.add_span_processor(IdentityProcessor())


def init(config: Config | None = None) -> TracerProvider:
    """Install the ctxflow tracer provider and W3C propagators. Idempotent: returns the provider.

    Reads only `OTEL_*` (service name, exporter endpoint, headers...) and `CTXFLOW_*` variables.
    """
    global _provider
    with _lock:
        if _provider is not None:
            return _provider
        resource = Resource.create(
            {
                "telemetry.distro.name": DISTRO_NAME,
                "telemetry.distro.version": version(DISTRO_NAME),
            }
        )
        provider = TracerProvider(resource=resource)
        # Processors run in order: identity first, so later ones and the exporter see it.
        add_processors(provider, config or Config.from_env())
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        propagate.set_global_textmap(
            CompositePropagator([TraceContextTextMapPropagator(), W3CBaggagePropagator()])
        )
        _provider = provider
        return provider
