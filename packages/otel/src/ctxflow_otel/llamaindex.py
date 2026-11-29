"""LlamaIndex agent, LLM and tool spans: the OpenInference instrumentor, activated by ctxflow.

Needs the `[llamaindex]` extra. OpenTelemetry auto-instrumentation skips the stock OpenInference
entry point `llama_index` whenever its declared extra (`llama-index-multi-modal-llms-openai`) is
missing, and a normal LlamaIndex app does not install that package. So ctxflow registers its own
entry point under the same name, which activates the instrumentor with `skip_dep_check=True`, and
the distro skips the stock one (`CtxflowDistro.load_instrumentor`).

Only `ctxflow-instrument` activates it (the zero-code path); `init()` does not, so your own
`LlamaIndexInstrumentor().instrument(config=...)` after `init()` is the one in effect. Under
`ctxflow-instrument` such a call is ignored (the instrumentor already runs; OpenTelemetry only logs
that it is already instrumented): configure what is hidden with the `OPENINFERENCE_HIDE_*`
variables, or set `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=llama_index` and make your own call.

Text follows ADR-016: prompts, answers, tool results and retrieved documents (with their metadata,
so the C1 keys survive) leave as the app wrote them. Only embeddings are hidden: the embedding span
repeats the query text and carries the full vector, and no ctxflow signal reads either. The
instrumentor's retriever spans are kept: they give the read-side item identity. They make a manual
`retrieval` span around a LlamaIndex retriever unnecessary. If you keep one inside an agent tool,
the two spans are siblings and the core counts two retrievals with the same items until it
merges them (outside an agent, the retriever span is a child of yours and counts once).
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING, Final

from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

from ctxflow_otel.instrumentors import is_disabled, library_installed

if TYPE_CHECKING:
    from openinference.instrumentation import TraceConfig
__all__ = ["LlamaIndexAgentInstrumentor", "instrument_llamaindex", "trace_config"]

_log = logging.getLogger(__name__)
_NAME: Final = "llama_index"  # the stock entry point name: one name opts out of both


def trace_config() -> TraceConfig:
    """`TraceConfig` hiding embedding text and vectors; the rest keeps OpenInference defaults."""
    from openinference.instrumentation import TraceConfig  # noqa: PLC0415

    return TraceConfig(hide_embeddings_text=True, hide_embeddings_vectors=True)


def instrument_llamaindex() -> bool:
    """Activate the OpenInference LlamaIndex instrumentor with `trace_config()`. Idempotent.

    Returns False (and does nothing) if `llama-index-core` or the instrumentor is not installed or
    if `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` names `llama_index`. If it already runs (ctxflow's
    or the user's own call) its configuration is kept. `ctxflow-instrument` calls this through the
    `llama_index` entry point.
    """
    if is_disabled(_NAME) or not library_installed("llama_index.core"):
        return False
    try:
        from openinference.instrumentation.llama_index import (  # noqa: PLC0415
            LlamaIndexInstrumentor,
        )
    except ImportError:
        _log.info('LlamaIndex agent spans need the extra: pip install "ctxflow-otel[llamaindex]"')
        return False
    instrumentor = LlamaIndexInstrumentor()
    if not instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.instrument(config=trace_config(), skip_dep_check=True)
    return True


class LlamaIndexAgentInstrumentor(BaseInstrumentor):
    """The `opentelemetry_instrumentor` entry point `llama_index` of ctxflow-otel."""

    def instrumentation_dependencies(self) -> Collection[str]:
        """None: the dependency check is the one this entry point exists to bypass."""
        return ()

    def _instrument(self, **kwargs: object) -> None:
        instrument_llamaindex()

    def _uninstrument(self, **kwargs: object) -> None:
        try:
            from openinference.instrumentation.llama_index import (  # noqa: PLC0415
                LlamaIndexInstrumentor,
            )
        except ImportError:
            return
        LlamaIndexInstrumentor().uninstrument()
