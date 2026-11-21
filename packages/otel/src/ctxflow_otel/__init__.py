"""ctxflow OpenTelemetry distribution for Python.

Three integration levels: `ctxflow-instrument python app.py` (no code), `init()` (one line) and
`attach(provider)` (processors only, for a provider you own).
"""

import logging
import threading
import weakref

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import ProxyTracerProvider

from ctxflow_otel.config import Config
from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_otel.distro import CtxflowConfigurator, custody_processor_factory
from ctxflow_otel.identity import IdentityProcessor

__all__ = ["Config", "CustodySpanExporter", "IdentityProcessor", "attach", "init"]

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_provider: TracerProvider | None = None
_config: Config | None = None
_attached: weakref.WeakSet[TracerProvider] = weakref.WeakSet()


def attach(provider: TracerProvider, config: Config | None = None) -> None:
    """Add ctxflow to an existing `TracerProvider` ("processors only"). Idempotent per provider.

    Adds `IdentityProcessor` and a `BatchSpanProcessor` over the custody exporter
    (an `OTLPSpanExporter` that reads `OTEL_EXPORTER_OTLP_*`).
    Everything that reaches ctxflow passed the custody.
    The other exporters of the same provider are not altered and still see the raw spans.
    """
    cfg = config or Config.from_env()
    with _lock:
        if provider in _attached:
            return
        _attached.add(provider)
    provider.add_span_processor(IdentityProcessor())
    provider.add_span_processor(custody_processor_factory(cfg)(OTLPSpanExporter()))


def init(config: Config | None = None) -> TracerProvider:
    """Install the ctxflow tracer provider. Idempotent: returns the provider.

    Uses the same `CtxflowConfigurator` as `ctxflow-instrument`, so it reads the `OTEL_*`
    variables (exporter, endpoint, service name, propagators...) and the `CTXFLOW_*` ones. If an
    SDK provider is already the global one, ctxflow is attached to it instead of creating a new
    provider; any other provider type is an error.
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
        attach(current, cfg)
        provider = current
    elif isinstance(current, ProxyTracerProvider):
        CtxflowConfigurator().configure(ctxflow_config=cfg)
        installed = trace.get_tracer_provider()
        if not isinstance(installed, TracerProvider):
            raise RuntimeError("The ctxflow configurator did not install an SDK TracerProvider")
        provider = installed
    else:
        raise RuntimeError(
            f"A non-SDK tracer provider ({type(current).__name__}) is already set; "
            "ctxflow_otel needs the OpenTelemetry SDK TracerProvider"
        )
    with _lock:
        _provider, _config = provider, cfg
    return provider
