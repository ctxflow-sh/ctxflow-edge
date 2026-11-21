"""Ingestion extras: C1 chunk metadata, `ingest.*` spans and optional deterministic chunk ids (C2).

`instrument_ingest()` enables every extra whose library is installed (`ctxflow-otel[llamaindex]`,
`ctxflow-otel[docling]`).
Nothing here imports the ingestion libraries: an app that never ingests never loads them. The
extras register themselves on first import of their library. The shared helpers are in
`ctxflow_otel.ingest.common`; the LlamaIndex API (`ctxflow_transformations`, `load_documents`) is
in `ctxflow_otel.ingest.llamaindex`; the Docling hooks are in `ctxflow_otel.ingest.docling`.
"""

import importlib.util
import logging
from collections.abc import Collection
from typing import Any

import wrapt
from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

from ctxflow_otel.config import Config

__all__ = ["DoclingIngestInstrumentor", "LlamaIndexIngestInstrumentor", "instrument_ingest"]

_log = logging.getLogger(__name__)


class LlamaIndexIngestInstrumentor(BaseInstrumentor):
    """Registers the LlamaIndex span handler when `llama_index.core` is (or gets) imported."""

    _handler: Any = None
    _active: bool = False

    def instrumentation_dependencies(self) -> Collection[str]:
        """The LlamaIndex versions this extra is tested with."""
        return ("llama-index-core >= 0.14, < 0.15",)

    def _instrument(self, **kwargs: Any) -> None:
        config = kwargs.get("config")
        deterministic = (
            config if isinstance(config, Config) else Config.from_env()
        ).deterministic_ids
        self._active = True

        def register(_module: object) -> None:
            if not self._active or self._handler is not None:
                return
            from ctxflow_otel.ingest import llamaindex

            self._handler = llamaindex.install_handler(deterministic)

        wrapt.register_post_import_hook(register, "llama_index.core")

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        if self._handler is not None:
            from ctxflow_otel.ingest import llamaindex

            llamaindex.uninstall_handler(self._handler)
            self._handler = None


class DoclingIngestInstrumentor(BaseInstrumentor):
    """Wraps Docling's `DocumentConverter.convert_all` (and the LlamaIndex `DoclingReader`)."""

    _active: bool = False

    def instrumentation_dependencies(self) -> Collection[str]:
        """The Docling versions this extra is tested with."""
        return ("docling >= 2.150, < 3",)

    def _instrument(self, **kwargs: Any) -> None:
        self._active = True

        def converter(_module: object) -> None:
            if self._active:
                from ctxflow_otel.ingest import docling

                docling.install_converter()

        def reader(_module: object) -> None:
            if self._active:
                from ctxflow_otel.ingest import docling

                docling.install_reader()

        wrapt.register_post_import_hook(converter, "docling.document_converter")
        wrapt.register_post_import_hook(reader, "llama_index.readers.docling.base")

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        from ctxflow_otel.ingest import docling

        docling.uninstall()


def _installed(module: str) -> bool:
    """True if `module` can be imported, without importing it (its parent package may load)."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def instrument_ingest(config: Config | None = None) -> list[str]:
    """Enable the ingestion extras whose library is installed in a supported version. Idempotent.

    Returns the names of the extras enabled (empty if none): an extra is enabled now if its
    library is already imported, else the moment the app imports it. `init()` calls this;
    `ctxflow-instrument` gets the same instrumentors through their entry points. `attach()` does
    not: call this yourself if you own the provider. Chunk ids are deterministic if
    `config.deterministic_ids` (env `CTXFLOW_DETERMINISTIC_IDS`) is on.
    """
    cfg = config or Config.from_env()
    enabled: list[str] = []
    if _installed("llama_index.core"):
        instrumentor = LlamaIndexIngestInstrumentor()
        conflict = get_dependency_conflicts(instrumentor.instrumentation_dependencies())
        if conflict is not None:
            _log.warning("LlamaIndex ingestion extra not enabled: %s", conflict)
        else:
            if not instrumentor.is_instrumented_by_opentelemetry:
                instrumentor.instrument(config=cfg)
            enabled.append("llamaindex")
    if _installed("docling"):
        docling = DoclingIngestInstrumentor()
        conflict = get_dependency_conflicts(docling.instrumentation_dependencies())
        if conflict is not None:
            _log.warning("Docling ingestion extra not enabled: %s", conflict)
        else:
            if not docling.is_instrumented_by_opentelemetry:
                docling.instrument()
            enabled.append("docling")
    return enabled
