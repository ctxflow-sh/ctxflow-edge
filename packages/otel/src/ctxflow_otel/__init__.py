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
from ctxflow_otel.conversation import conversation
from ctxflow_otel.distro import (
    configure_sdk,
    export_processor_factory,
    installed,
    usage_processors,
    warn_ignored_custody,
)
from ctxflow_otel.identity import IdentityProcessor
from ctxflow_otel.ingest import instrument_ingest
from ctxflow_otel.ingest.common import content_hash, source_hash
from ctxflow_otel.llamaindex import instrument_llamaindex
from ctxflow_otel.mcp import instrument_mcp

__all__ = [
    "Config",
    "IdentityProcessor",
    "attach",
    "content_hash",
    "conversation",
    "init",
    "source_hash",
]

_log = logging.getLogger(__name__)
_lock = threading.RLock()
_provider: TracerProvider | None = None
_config: Config | None = None
_attached: weakref.WeakSet[TracerProvider] = weakref.WeakSet()


def attach(provider: TracerProvider, config: Config | None = None) -> None:
    """Add ctxflow to an existing `TracerProvider` ("processors only"). Idempotent per provider.

    Adds `IdentityProcessor`, `UsageProcessor` (unless `CTXFLOW_USAGE=off`: it scores each turn
    from the text the spans hold) and a `BatchSpanProcessor` over an `OTLPSpanExporter` (it reads
    `OTEL_EXPORTER_OTLP_*`): content, ids and hashes leave as they are, and retrieval spans get
    their item identity.
    The other exporters of the same provider are not altered and still see the raw spans.
    """
    cfg = config or Config.from_env()
    with _lock:
        if provider in _attached:
            return
        _attached.add(provider)
    warn_ignored_custody()
    provider.add_span_processor(IdentityProcessor())
    for processor in usage_processors(cfg, provider):
        provider.add_span_processor(processor)
    provider.add_span_processor(export_processor_factory()(OTLPSpanExporter()))


def init(config: Config | None = None) -> TracerProvider:
    """Install the ctxflow tracer provider. Idempotent: returns the provider.

    Uses the same `CtxflowConfigurator` as `ctxflow-instrument`, so it reads the `OTEL_*`
    variables (exporter, endpoint, service name, propagators...) and the `CTXFLOW_*` ones. If an
    SDK provider is already the global one, ctxflow is attached to it instead of creating a new
    provider; any other provider type is an error. If the `[mcp]` extra is installed, the MCP SDK
    is instrumented so trace context and baggage travel in `params._meta`. LlamaIndex agent, LLM
    and tool spans (`[llamaindex]`, OpenInference) and the ingestion extras installed are enabled
    too (`instrument_llamaindex()`, `instrument_ingest()`).
    """
    global _provider, _config
    cfg = config or Config.from_env()
    with _lock:
        if _provider is not None:
            if config is not None and config != _config:
                _log.warning("init() called again with a different config; keeping the first one")
            return _provider
        current = trace.get_tracer_provider()
        ours = installed()
        if ours is not None and ours[0] is current:
            # `ctxflow-instrument` (or an earlier configure) already installed the pipeline.
            provider, used = ours
            if config is not None and config != used:
                _log.warning("init() config differs from the one already in use; keeping that one")
            cfg = used
        elif isinstance(current, TracerProvider):
            _log.warning("A TracerProvider is already set; adding ctxflow processors to it")
            attach(current, cfg)
            provider = current
        elif isinstance(current, ProxyTracerProvider):
            configure_sdk(cfg)
            created = installed()
            if created is None or created[0] is not trace.get_tracer_provider():
                raise RuntimeError(
                    "The ctxflow configurator did not install an SDK TracerProvider "
                    "(is OTEL_SDK_DISABLED set, or did another provider win a race?)"
                )
            provider = created[0]
        else:
            raise RuntimeError(
                f"A non-SDK tracer provider ({type(current).__name__}) is already set; "
                "ctxflow_otel needs the OpenTelemetry SDK TracerProvider"
            )
        _provider, _config = provider, cfg
        instrument_mcp()
        instrument_llamaindex()
        instrument_ingest(cfg)
        return provider
