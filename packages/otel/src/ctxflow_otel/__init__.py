"""ctxflow OpenTelemetry distribution for Python."""

import logging
import threading
import weakref
from importlib.metadata import version

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import ProxyTracerProvider

from ctxflow_otel.config import Config
from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_otel.identity import IdentityProcessor

__all__ = ["Config", "CustodySpanExporter", "IdentityProcessor", "add_processors", "init"]

DISTRO_NAME = "ctxflow-otel"

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_provider: TracerProvider | None = None
_config: Config | None = None
_prepared: weakref.WeakSet[TracerProvider] = weakref.WeakSet()


def add_processors(provider: TracerProvider, config: Config | None = None) -> None:
    """Add the ctxflow span processors to an existing `TracerProvider` ("processors only").

    Idempotent per provider.
    """
    del config  # reserved: T5 replaces this function
    with _lock:
        if provider in _prepared:
            return
        _prepared.add(provider)
        provider.add_span_processor(IdentityProcessor())


def init(config: Config | None = None) -> TracerProvider:
    """Install the ctxflow tracer provider. Idempotent: returns the provider.

    Reads only `OTEL_*` (service name, exporter endpoint, propagators...) and `CTXFLOW_*`
    variables. If an SDK provider is already the global one, the ctxflow processors are added
    to it instead of creating a new provider; any other provider type is an error.
    """
    global _provider, _config
    cfg = config or Config.from_env()
    with _lock:
        if _provider is not None:
            if cfg != _config:
                _log.warning("init() called again with a different config; keeping the first one")
            return _provider
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        _log.warning("A TracerProvider is already set; adding ctxflow processors to it")
        add_processors(current, cfg)
        with _lock:
            _provider, _config = current, cfg
        return current
    if not isinstance(current, ProxyTracerProvider):
        raise RuntimeError(
            f"A non-SDK tracer provider ({type(current).__name__}) is already set; "
            "ctxflow_otel needs the OpenTelemetry SDK TracerProvider"
        )
    resource = Resource.create(
        {
            "telemetry.distro.name": DISTRO_NAME,
            "telemetry.distro.version": version(DISTRO_NAME),
        }
    )
    provider = TracerProvider(resource=resource)
    trace.set_tracer_provider(provider)
    if trace.get_tracer_provider() is not provider:
        raise RuntimeError("Another tracer provider was installed concurrently")
    # Identity first, so later processors and the exporter see its attributes.
    add_processors(provider, cfg)
    exporter: SpanExporter = OTLPSpanExporter()
    if cfg.custody:
        key = cfg.hmac_key.encode("utf-8") if cfg.hmac_key else None
        exporter = CustodySpanExporter(exporter, key)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    with _lock:
        _provider, _config = provider, cfg
    return provider
