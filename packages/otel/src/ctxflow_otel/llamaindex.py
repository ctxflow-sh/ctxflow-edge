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

import functools
import logging
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Any, Final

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


_PATCHED_ATTR: Final = "_ctxflow_list_tolerant"
_GET_VALUE_AT: Final = 1  # position of `get_value` in `_get_token_counts_impl(usage, get_value)`


def patch_token_counts() -> bool:
    """Make OpenInference's token extraction tolerate list-shaped usage details. Idempotent.

    `_get_token_counts_impl` reads `prompt_tokens_details` and `completion_tokens_details` as
    OpenAI mappings. Gemini (`llama-index-llms-google-genai`) puts a list of per-modality counts
    there, so `get_value` raised `AttributeError: 'list' object has no attribute 'get'` on every
    `LLMChatEndEvent` and the counts after that line (reasoning, cache read) were lost. The
    wrapper answers `None` for a list or tuple and delegates everything else, so OpenAI and
    Anthropic shapes are untouched. Returns False if the private function is not there (an
    OpenInference release that renamed it: nothing to patch, the stock behaviour applies).
    """
    try:
        from openinference.instrumentation.llama_index import _handler  # noqa: PLC0415
    except ImportError:
        return False
    original = getattr(_handler, "_get_token_counts_impl", None)
    if original is None:
        _log.debug("OpenInference has no _get_token_counts_impl: token patch not applied")
        return False
    if getattr(original, _PATCHED_ATTR, False):
        return True

    def tolerant(*args: Any, **kwargs: Any) -> Any:
        """`original` with a `get_value` (2nd argument) that reads a list as absent."""

        def safe(get_value: Callable[[Any, str], Any]) -> Callable[[Any, str], Any]:
            def safe_get(obj: Any, key: str) -> Any:
                return None if isinstance(obj, list | tuple) else get_value(obj, key)

            return safe_get

        if len(args) > _GET_VALUE_AT:
            args = (args[0], safe(args[1]), *args[2:])
        elif "get_value" in kwargs:
            kwargs["get_value"] = safe(kwargs["get_value"])
        return original(*args, **kwargs)

    functools.update_wrapper(tolerant, original)  # also sets __wrapped__
    setattr(tolerant, _PATCHED_ATTR, True)
    _handler._get_token_counts_impl = tolerant
    return True


def unpatch_token_counts() -> None:
    """Undo `patch_token_counts` (no-op if it is not applied)."""
    try:
        from openinference.instrumentation.llama_index import _handler  # noqa: PLC0415
    except ImportError:
        return
    current = getattr(_handler, "_get_token_counts_impl", None)
    if current is not None and getattr(current, _PATCHED_ATTR, False):
        _handler._get_token_counts_impl = current.__wrapped__


def instrument_llamaindex() -> bool:
    """Activate the OpenInference LlamaIndex instrumentor with `trace_config()`. Idempotent.

    Returns False (and does nothing) if `llama-index-core` or the instrumentor is not installed or
    if `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` names `llama_index`. If it already runs (ctxflow's
    or the user's own call) its configuration is kept. `ctxflow-instrument` calls this through the
    `llama_index` entry point. It also applies `patch_token_counts()` (Gemini usage shape).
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
    patch_token_counts()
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
        unpatch_token_counts()
