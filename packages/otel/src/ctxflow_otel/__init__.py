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

from ctxflow_otel.agent_turn import agent_turn
from ctxflow_otel.config import Config
from ctxflow_otel.conversation import conversation
from ctxflow_otel.data_operation import data_operation, declare_data_operation
from ctxflow_otel.data_read import data_read, declare_data_read
from ctxflow_otel.data_write import data_write, data_write_span
from ctxflow_otel.distro import (
    configure_sdk,
    export_processor_factory,
    installed,
    warn_ignored_custody,
    warn_ignored_usage,
)
from ctxflow_otel.identity import IdentityProcessor
from ctxflow_otel.ingest import instrument_ingest
from ctxflow_otel.ingest.common import chunk_id, content_hash, source_hash
from ctxflow_otel.instrumentors import library_installed
from ctxflow_otel.langchain import RootRunProcessor
from ctxflow_otel.mcp import instrument_mcp
from ctxflow_otel.pipeline import (
    Artifact,
    PlainValue,
    artifact,
    pipeline,
    plain_value_id,
    step,
    step_attributes,
)
from ctxflow_otel.prompt import Prompt, prompt
from ctxflow_otel.selection import selection
from ctxflow_otel.tool import tool

__all__ = [
    "Artifact",
    "Config",
    "IdentityProcessor",
    "PlainValue",
    "Prompt",
    "agent_turn",
    "artifact",
    "attach",
    "chunk_id",
    "content_hash",
    "conversation",
    "data_operation",
    "data_read",
    "data_write",
    "data_write_span",
    "declare_data_operation",
    "declare_data_read",
    "init",
    "pipeline",
    "plain_value_id",
    "prompt",
    "selection",
    "source_hash",
    "step",
    "step_attributes",
    "tool",
]

_log = logging.getLogger(__name__)
_lock = threading.RLock()
_provider: TracerProvider | None = None
_config: Config | None = None
_attached: weakref.WeakSet[TracerProvider] = weakref.WeakSet()


def attach(provider: TracerProvider, config: Config | None = None) -> None:
    """Add ctxflow to an existing `TracerProvider` ("processors only"). Idempotent per provider.

    Adds `IdentityProcessor` and a `BatchSpanProcessor` over an `OTLPSpanExporter` (it reads
    `OTEL_EXPORTER_OTLP_*`): content leaves as it is, except what `ItemIdentityExporter` adds or
    changes (retrieval item identity, LangChain agent turns and failed model calls).
    The other exporters of the same provider still see the raw spans; there, a LangChain root run
    has the extra attribute `ctxflow_otel.root_run`, and `ctxflow_otel.structured_response` if its
    model gave a structured response.
    `config` has no setting that applies here today; it is kept so callers do not break.
    """
    with _lock:
        if provider in _attached:
            return
        _attached.add(provider)
    warn_ignored_custody()
    warn_ignored_usage()
    provider.add_span_processor(IdentityProcessor())
    provider.add_span_processor(RootRunProcessor())
    provider.add_span_processor(export_processor_factory()(OTLPSpanExporter()))


def init(config: Config | None = None) -> TracerProvider:
    """Install the ctxflow tracer provider. Idempotent: returns the provider.

    Uses the same `CtxflowConfigurator` as `ctxflow-instrument`, so it reads the `OTEL_*`
    variables (exporter, endpoint, service name, propagators...) and the `CTXFLOW_*` ones. If an
    SDK provider is already the global one, ctxflow is attached to it instead of creating a new
    provider; any other provider type is an error. If the `[mcp]` extra is installed, the MCP SDK
    is instrumented so trace context and baggage travel in `params._meta`. The ingestion extras
    installed (`[llamaindex]`) are enabled too (`instrument_ingest()`), and so is the capture of
    LlamaIndex node postprocessors. LlamaIndex agent spans are not: instrument
    `LlamaIndexInstrumentor` yourself, with your own `TraceConfig`.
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
        instrument_ingest(cfg)
        if library_installed("llama_index.core"):
            from ctxflow_otel.postprocessors import instrument_postprocessors  # noqa: PLC0415

            instrument_postprocessors()
        return provider
