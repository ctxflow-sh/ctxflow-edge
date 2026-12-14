"""Ingestion extras: C1 chunk metadata, `ingest.*` spans and optional deterministic chunk ids (C2).

`instrument_ingest()` enables every extra whose library is installed (`ctxflow-otel[llamaindex]`,
`[docling]`, `[unstructured]`). Nothing here imports the ingestion libraries: an app that never
ingests never loads them. The extras register themselves on first import of their library. The
shared helpers are in `ctxflow_otel.ingest.common`; the LlamaIndex API is in
`ctxflow_otel.ingest.llamaindex`, the Docling hooks in `ctxflow_otel.ingest.docling`, the
Unstructured wrappers in `ctxflow_otel.ingest.unstructured` and `.unstructured_pipeline`.
"""

import importlib.util
import logging
import sys
from collections.abc import Callable, Collection
from typing import Any

import wrapt
from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.instrumentation.utils import unwrap

from ctxflow_otel.config import Config
from ctxflow_otel.ingest.common import delete_span

__all__ = ["LlamaIndexIngestInstrumentor", "UnstructuredIngestInstrumentor", "instrument_ingest"]
__all__ = [
    "DoclingIngestInstrumentor",
    "LlamaIndexIngestInstrumentor",
    "UnstructuredIngestInstrumentor",
    "delete_span",
    "instrument_ingest",
]

_log = logging.getLogger(__name__)


class LlamaIndexIngestInstrumentor(BaseInstrumentor):
    """Registers the LlamaIndex span handler when `llama_index.core` is (or gets) imported."""

    _handler: Any = None
    _active: bool = False
    _generation: int = 0  # a hook registered by an earlier instrument() must not run
    _pending: Callable[[], None] | None = None  # install deferred by a re-entrant import

    def instrumentation_dependencies(self) -> Collection[str]:
        """The LlamaIndex versions this extra is tested with."""
        return ("llama-index-core >= 0.14, < 0.15",)

    def _instrument(self, **kwargs: Any) -> None:
        deterministic = _deterministic_ids(kwargs.get("config"))
        self._active = True
        self._generation += 1
        generation = self._generation

        def register(_module: object) -> None:
            if generation != self._generation or not self._active or self._handler is not None:
                return
            module = sys.modules.get("ctxflow_otel.ingest.llamaindex")
            if module is not None and not hasattr(module, "install_handler"):
                # This hook fired while `ctxflow_otel.ingest.llamaindex` is itself importing
                # `llama_index.core`: that module finishes the install when its import ends.
                self._pending = lambda: register(None)
                return
            from ctxflow_otel.ingest import llamaindex

            self._handler = llamaindex.install_handler(deterministic)

        wrapt.register_post_import_hook(register, "llama_index.core")

    def finish_pending_install(self) -> None:
        """Install the handler that a re-entrant import of the llamaindex module deferred."""
        pending, self._pending = self._pending, None
        if pending is not None:
            pending()

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        self._pending = None
        if self._handler is not None:
            from ctxflow_otel.ingest import llamaindex

            llamaindex.uninstall_handler(self._handler)
            self._handler = None


_PARTITIONERS = (
    "md",
    "text",
    "html",
    "csv",
    "tsv",
    "email",
    "json",
    "ndjson",
    "rst",
    "org",
    "rtf",
) + ("epub", "xml", "docx", "doc", "pptx", "ppt", "odt", "msg", "xlsx", "pdf", "image")
# Targets of the Unstructured extra: module -> ("kind", names). Plain data: nothing is imported.
_UNSTRUCTURED_TARGETS: dict[str, tuple[str, tuple[str, ...]]] = {
    "unstructured.partition.auto": ("parse", ("partition",)),
    **{f"unstructured.partition.{m}": ("parse", (f"partition_{m}",)) for m in _PARTITIONERS},
    "unstructured.chunking.dispatch": ("chunk", ("chunk",)),
    "unstructured.chunking.title": ("chunk", ("chunk_by_title",)),
    "unstructured.chunking.basic": ("chunk", ("chunk_elements",)),
    "unstructured_ingest.pipeline.pipeline": ("pipeline", ("Pipeline.run",)),
    "unstructured_ingest.pipeline.interfaces": (
        "pipeline",
        (
            "PipelineStep.run_async",
            "PipelineStep.asyncio_run",
            "PipelineStep.run",
            "BatchPipelineStep.run_batch",
        ),
    ),
    "unstructured_ingest.processes.chunker": ("pipeline", ("Chunker.run",)),
    "unstructured_ingest.processes.embedder": ("pipeline", ("Embedder.run",)),
}


_UNSTRUCTURED_POOL_MODULE = "unstructured_ingest.pipeline.interfaces"


class UnstructuredIngestInstrumentor(BaseInstrumentor):
    """Wraps Unstructured's partition/chunk functions and the `unstructured-ingest` pipeline.

    Each target is wrapped when its module is (or gets) imported; neither library is imported by
    `instrument()`. The pipeline targets are only registered if `unstructured_ingest` is installed.
    """

    _active: bool = False
    _generation: int = 0  # a hook registered by an earlier instrument() must not run
    _wrapped: list[tuple[Any, str]]
    _undo_pools: list[Callable[[], None]]  # restore the `multiprocessing` of a module

    def instrumentation_dependencies(self) -> Collection[str]:
        """The Unstructured versions this extra is tested with (and the pipeline, if installed)."""
        deps = ["unstructured >= 0.27, < 0.28"]
        if _installed("unstructured_ingest"):
            deps.append("unstructured-ingest >= 1.12, < 1.13")
        return deps

    def _wrap(self, module: Any, name: str, wrapper: Any) -> None:
        owner: Any = module
        *path, attr = name.split(".")
        for part in path:
            owner = getattr(owner, part)
        current = getattr(owner, attr, None)
        if current is None:
            return
        if (owner, attr) in self._wrapped:
            return
        if isinstance(current, wrapt.ObjectProxy):
            _log.warning(
                "%s.%s is already wrapped by another instrumentation: not wrapped by ctxflow",
                getattr(owner, "__name__", owner),
                attr,
            )
            return
        wrapt.wrap_function_wrapper(owner, attr, wrapper)
        self._wrapped.append((owner, attr))

    def _instrument(self, **kwargs: Any) -> None:
        deterministic = _deterministic_ids(kwargs.get("config"))
        self._active = True
        self._generation += 1
        generation = self._generation
        self._wrapped = []
        self._undo_pools = []
        wrappers: dict[str, Any] = {}

        def wrapper_for(kind: str, name: str) -> Any:
            if kind == "parse":
                from ctxflow_otel.ingest import unstructured

                return unstructured.wrap_parse
            if kind == "chunk":
                if "chunk" not in wrappers:
                    from ctxflow_otel.ingest import unstructured

                    wrappers["chunk"] = unstructured.make_chunk_wrapper(deterministic)
                return wrappers["chunk"]
            if "pipeline" not in wrappers:
                from ctxflow_otel.ingest import unstructured_pipeline

                wrappers["pipeline"] = unstructured_pipeline.make_pipeline_wrappers(deterministic)
            return wrappers["pipeline"][name]

        for module_name, (kind, names) in _UNSTRUCTURED_TARGETS.items():
            if kind == "pipeline" and not _installed("unstructured_ingest"):
                continue

            def register(
                module: Any,
                kind: str = kind,
                names: tuple[str, ...] = names,
                module_name: str = module_name,
            ) -> None:
                if generation != self._generation or not self._active:
                    return
                for name in names:
                    self._wrap(module, name, wrapper_for(kind, name))
                if module_name == _UNSTRUCTURED_POOL_MODULE:
                    self._undo_pools.append(wrapper_for("pipeline", "install_worker_pool")(module))

            wrapt.register_post_import_hook(register, module_name)

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        for owner, attr in self._wrapped:
            unwrap(owner, attr)
        self._wrapped = []
        for undo in self._undo_pools:
            undo()
        self._undo_pools = []


class DoclingIngestInstrumentor(BaseInstrumentor):
    """Wraps Docling's `DocumentConverter.convert_all` (and the LlamaIndex `DoclingReader`)."""

    _active: bool = False
    _generation: int = 0  # a hook registered by an earlier instrument() must not run

    def instrumentation_dependencies(self) -> Collection[str]:
        """The Docling versions this extra is tested with."""
        return ("docling >= 2.150, < 3",)

    def _instrument(self, **kwargs: Any) -> None:
        self._active = True
        self._generation += 1
        generation = self._generation

        def converter(_module: object) -> None:
            if self._active and generation == self._generation:
                from ctxflow_otel.ingest import docling

                docling.install_converter()

        def reader(_module: object) -> None:
            if self._active and generation == self._generation:
                from ctxflow_otel.ingest import docling

                docling.install_reader()

        wrapt.register_post_import_hook(converter, "docling.document_converter")
        wrapt.register_post_import_hook(reader, "llama_index.readers.docling.base")

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        from ctxflow_otel.ingest import docling

        docling.uninstall()


def _deterministic_ids(config: object) -> bool:
    """`deterministic_ids` of the `config` passed to `instrument()`, else of the environment."""
    return (config if isinstance(config, Config) else Config.from_env()).deterministic_ids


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
    if _installed("unstructured"):
        unstructured_instrumentor = UnstructuredIngestInstrumentor()
        conflict = get_dependency_conflicts(
            unstructured_instrumentor.instrumentation_dependencies()
        )
        if conflict is not None:
            _log.warning("Unstructured ingestion extra not enabled: %s", conflict)
        else:
            if not unstructured_instrumentor.is_instrumented_by_opentelemetry:
                unstructured_instrumentor.instrument(config=cfg)
            enabled.append("unstructured")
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
