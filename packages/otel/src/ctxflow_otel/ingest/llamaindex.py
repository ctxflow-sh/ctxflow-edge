"""LlamaIndex ingestion extra (`ctxflow-otel[llamaindex]`).

Extension points used (all public): the global instrumentation dispatcher of
`llama_index.core.instrumentation` (a span handler) and the `transformations` list of
`IngestionPipeline`. The dispatcher already reports every `IngestionPipeline.run/arun`, handing
the handler the pipeline instance. Around each run the handler swaps the pipeline's node parsers
and embedding models for thin `TransformComponent` wrappers and puts the original list back when
the run ends. A wrapper calls the real component and adds C1 metadata, optional deterministic ids
and the `ingest.*` spans. Why not a pure dispatcher/event handler: the dispatcher has no span or
event around the node parser or the vector store, and a span handler cannot change the nodes
before the next transformation embeds them (ids must be final before that). Why not a custom
`TransformComponent` for the user to add: it would be a manual step, not an extra that `init()`
enables. No LlamaIndex class is patched.

Spans: `ingest.run` (the pipeline run), `ingest.document` (one per input document, around its
`ingest.chunk`), `ingest.embed` (per document), `ingest.upsert` (from the end of the last
transformation to the end of the run: vector store write and docstore update) and `ingest.parse`
(`load_documents`, one per file). `ingest.delete` has no LlamaIndex hook and is not emitted.
Chunks of a document are produced one document at a time, so each span has one source.

Document identity (C1): `ctxflow.source_id` / `ctxflow.source_version` / `ctxflow.source_hash` in
the metadata of the input document win; otherwise the source id is the `file_path` metadata or the
document id, the version comes from `source_version()` / `CTXFLOW_SOURCE_VERSION`, and the hash is
the sha256 of the document text (use `load_documents` to hash the original file instead).
"""

import inspect
import logging
from collections.abc import Collection, Iterable, Sequence
from contextvars import ContextVar
from itertools import groupby
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import (
    EMBED_MODEL,
    ID_MODE,
    INGEST_PARSE_SPAN,
    INGEST_RUN_SPAN,
    INGEST_UPSERT_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
    IdMode,
)
from llama_index.core import Document, SimpleDirectoryReader
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.ingestion import IngestionPipeline
from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]
from llama_index.core.instrumentation.span import BaseSpan
from llama_index.core.instrumentation.span_handlers import BaseSpanHandler
from llama_index.core.node_parser import NodeParser
from llama_index.core.schema import (
    BaseNode,
    NodeRelationship,
    RelatedNodeInfo,
    TransformComponent,
)
from opentelemetry import context, trace
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.trace import Span
from pydantic import PrivateAttr

from ctxflow_otel.config import Config
from ctxflow_otel.ingest.common import (
    ChunkSource,
    chunk_ids,
    chunk_metadata,
    current_source_version,
    ingest_span,
    ingest_tracer,
    set_chunks,
    set_parse_chars,
    sha256_hex,
)

__all__ = ["LlamaIndexIngestInstrumentor", "load_documents"]

_log = logging.getLogger(__name__)
_RUN_SPANS: Final = ("IngestionPipeline.run-", "IngestionPipeline.arun-")
_UNVERSIONED: Final = "unversioned"


def _source_of(node: BaseNode) -> ChunkSource:
    """C1 identity of an input document (see the module docstring for the fallbacks)."""
    meta = node.metadata
    source_id = str(meta.get(SOURCE_ID) or meta.get("file_path") or node.node_id)
    version = str(meta.get(SOURCE_VERSION) or current_source_version() or "")
    if not version:
        _log.warning("No source version for %s: set CTXFLOW_SOURCE_VERSION", source_id)
        version = _UNVERSIONED
    digest = str(meta.get(SOURCE_HASH) or sha256_hex(node.get_content()))
    return ChunkSource(source_id, version, digest)


def _chunker_version(parser: NodeParser) -> str:
    """`llamaindex-<splitter>-<size>-<overlap>` from the parser class and its settings."""
    name = type(parser).__name__.removesuffix("Splitter").removesuffix("NodeParser").lower()
    parts = ["llamaindex", name or "parser"]
    for attr in ("chunk_size", "chunk_overlap"):
        value = getattr(parser, attr, None)
        if isinstance(value, int):
            parts.append(str(value))
    return "-".join(parts)


def _reassign_ids(nodes: Sequence[BaseNode], ids: Sequence[str]) -> None:
    """Replace node ids and keep the previous/next links pointing at the new ids."""
    new_id = {node.node_id: ids[i] for i, node in enumerate(nodes)}
    for node in nodes:
        for rel in (NodeRelationship.PREVIOUS, NodeRelationship.NEXT):
            related = node.relationships.get(rel)
            if isinstance(related, RelatedNodeInfo) and related.node_id in new_id:
                related.node_id = new_id[related.node_id]
    for node, chunk in zip(nodes, ids, strict=True):
        node.id_ = chunk


def _hide_from_models(node: BaseNode, keys: Iterable[str]) -> None:
    """Keep ctxflow keys out of the text that embedding models and LLMs see."""
    for key in keys:
        if key not in node.excluded_embed_metadata_keys:
            node.excluded_embed_metadata_keys.append(key)
        if key not in node.excluded_llm_metadata_keys:
            node.excluded_llm_metadata_keys.append(key)


class _ChunkStage(TransformComponent):
    """Wraps a node parser: per document, C1 metadata, optional deterministic ids, spans.

    `source_version` is a snapshot taken at run start. It is a field only so that it takes part
    in the `IngestionPipeline` cache key (a new version must not reuse cached nodes).
    """

    inner: NodeParser
    deterministic: bool
    source_version: str | None

    def _finish(
        self, document: BaseNode, nodes: list[BaseNode], span: Span, source: ChunkSource
    ) -> None:
        chunker = _chunker_version(self.inner)
        mode = IdMode.DETERMINISTIC if self.deterministic else IdMode.DEFAULT
        if self.deterministic:
            _reassign_ids(nodes, chunk_ids(source, chunker, len(nodes)))
        meta = chunk_metadata(source, chunker, id_mode=mode)
        for node in nodes:
            node.metadata.update(meta)
            _hide_from_models(node, meta)
        set_chunks(span, [node.node_id for node in nodes])

    def _spans(self, source: ChunkSource) -> tuple[str, IdMode]:
        mode = IdMode.DETERMINISTIC if self.deterministic else IdMode.DEFAULT
        return _chunker_version(self.inner), mode

    def __call__(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        out: list[BaseNode] = []
        for document in nodes:
            source = _source_of(document)
            chunker, mode = self._spans(source)
            with (
                ingest_span("ingest.document", source, chunker_version=chunker, id_mode=mode),
                ingest_span("ingest.chunk", source, chunker_version=chunker, id_mode=mode) as span,
            ):
                produced = list(self.inner([document], **kwargs))
                self._finish(document, produced, span, source)
            out.extend(produced)
        return out

    async def acall(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        out: list[BaseNode] = []
        for document in nodes:
            source = _source_of(document)
            chunker, mode = self._spans(source)
            with (
                ingest_span("ingest.document", source, chunker_version=chunker, id_mode=mode),
                ingest_span("ingest.chunk", source, chunker_version=chunker, id_mode=mode) as span,
            ):
                produced = list(await self.inner.acall([document], **kwargs))
                self._finish(document, produced, span, source)
            out.extend(produced)
        return out


class _EmbedStage(TransformComponent):
    """Wraps an embedding model: one `ingest.embed` span per document, and `embed_model`."""

    inner: BaseEmbedding

    @staticmethod
    def _groups(nodes: Sequence[BaseNode]) -> list[list[BaseNode]]:
        return [list(g) for _, g in groupby(nodes, key=lambda n: n.ref_doc_id)]

    def _source(self, group: Sequence[BaseNode]) -> ChunkSource | None:
        meta = group[0].metadata
        if SOURCE_ID not in meta:  # not produced by our chunk stage
            return None
        for node in group:
            node.metadata[EMBED_MODEL] = self.inner.model_name
            _hide_from_models(node, [EMBED_MODEL])
        return ChunkSource(
            str(meta[SOURCE_ID]), str(meta.get(SOURCE_VERSION, "")), str(meta.get(SOURCE_HASH, ""))
        )

    def __call__(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        out: list[BaseNode] = []
        for group in self._groups(nodes):
            source = self._source(group)
            if source is None:
                out.extend(self.inner(group, **kwargs))
                continue
            with ingest_span("ingest.embed", source, embed_model=self.inner.model_name) as span:
                out.extend(self.inner(group, **kwargs))
                set_chunks(span, [n.node_id for n in group])
        return out

    async def acall(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        out: list[BaseNode] = []
        for group in self._groups(nodes):
            source = self._source(group)
            if source is None:
                out.extend(await self.inner.acall(group, **kwargs))
                continue
            with ingest_span("ingest.embed", source, embed_model=self.inner.model_name) as span:
                out.extend(await self.inner.acall(group, **kwargs))
                set_chunks(span, [n.node_id for n in group])
        return out


class _RunState:
    """What the handler keeps for one open `IngestionPipeline.run`."""

    def __init__(self, span: Span, original: list[TransformComponent]) -> None:
        self.span = span
        self.original = original
        self.token = context.attach(trace.set_span_in_context(span))
        self.upsert: Span | None = None
        self.upsert_token: object | None = None

    def open_upsert(self, nodes: Sequence[BaseNode]) -> None:
        """Start `ingest.upsert` for the nodes that have an embedding (what the store receives)."""
        span = ingest_tracer().start_span(INGEST_UPSERT_SPAN)
        set_chunks(span, [n.node_id for n in nodes if n.embedding is not None])
        self.upsert = span
        self.upsert_token = context.attach(trace.set_span_in_context(span))

    def end(self, error: BaseException | None) -> None:
        """End `ingest.upsert` (if open) and `ingest.run`; an error marks both."""
        for span, token in ((self.upsert, self.upsert_token), (self.span, self.token)):
            if span is None:
                continue
            if token is not None:
                context.detach(token)  # type: ignore[arg-type]
            if error is not None:
                span.record_exception(error)
                span.set_status(trace.Status(trace.StatusCode.ERROR))
            span.end()


_current_run: ContextVar[_RunState | None] = ContextVar("ctxflow_ingest_run", default=None)


class _UpsertMarker(TransformComponent):
    """Last stage: opens `ingest.upsert`, which ends with the run (store write, docstore)."""

    def __call__(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        state = _current_run.get()
        if state is not None:
            state.open_upsert(nodes)
        return nodes

    async def acall(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        return self(nodes, **kwargs)


class _RunHandler(BaseSpanHandler[BaseSpan]):
    """Span handler: `IngestionPipeline.run/arun` becomes `ingest.run`; wrappers go in and out."""

    _deterministic: bool = PrivateAttr(default=False)
    _runs: dict[str, _RunState] = PrivateAttr(default_factory=dict)

    @classmethod
    def class_name(cls) -> str:
        """Class name."""
        return "CtxflowIngestSpanHandler"

    def new_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        parent_span_id: str | None = None,
        tags: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        if not (id_.startswith(_RUN_SPANS) and isinstance(instance, IngestionPipeline)):
            return None
        original = list(instance.transformations)
        version = current_source_version()
        wrapped: list[TransformComponent] = []
        for step in original:
            if isinstance(step, NodeParser):
                wrapped.append(
                    _ChunkStage(
                        inner=step, deterministic=self._deterministic, source_version=version
                    )
                )
            elif isinstance(step, BaseEmbedding):
                wrapped.append(_EmbedStage(inner=step))
            else:
                wrapped.append(step)
        wrapped.append(_UpsertMarker())
        instance.transformations = wrapped
        mode = IdMode.DETERMINISTIC if self._deterministic else IdMode.DEFAULT
        span = ingest_tracer().start_span(INGEST_RUN_SPAN, attributes={ID_MODE: mode.value})
        state = _RunState(span, original)
        _current_run.set(state)
        self._runs[id_] = state
        return BaseSpan(id_=id_)

    def _end(self, id_: str, instance: Any | None, error: BaseException | None) -> BaseSpan | None:
        state = self._runs.pop(id_, None)
        if state is None:
            return None
        if isinstance(instance, IngestionPipeline):
            instance.transformations = state.original
        _current_run.set(None)
        state.end(error)
        return BaseSpan(id_=id_)

    def prepare_to_exit_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        result: Any | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        return self._end(id_, instance, None)

    def prepare_to_drop_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        err: BaseException | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        return self._end(id_, instance, err)


def load_documents(root: str | Path, source_version: str, **reader_kwargs: Any) -> list[Document]:
    """Read the files under `root` with `SimpleDirectoryReader`, ready for an ingestion pipeline.

    Each document gets C1 metadata from the original file: `source_id` is the path relative to
    `root` without suffix, `source_hash` the sha256 of the file bytes. One `ingest.parse` span per
    file records the parsed text length (never the text). Extra keyword arguments go to the reader.
    """
    base = Path(root)

    def file_metadata(path: str) -> dict[str, str]:
        file = Path(path)
        return {
            SOURCE_ID: file.relative_to(base).with_suffix("").as_posix(),
            SOURCE_VERSION: source_version,
            SOURCE_HASH: sha256_hex(file.read_bytes()),
        }

    files = sorted(p for p in base.rglob("*") if p.is_file())
    documents: list[Document] = []
    for file in files:
        meta = file_metadata(str(file))
        source = ChunkSource(meta[SOURCE_ID], source_version, meta[SOURCE_HASH])
        with ingest_span(INGEST_PARSE_SPAN, source) as span:
            reader = SimpleDirectoryReader(
                input_files=[str(file)], file_metadata=file_metadata, **reader_kwargs
            )
            loaded = reader.load_data()
            for document in loaded:
                document.id_ = source.source_id
                document.excluded_embed_metadata_keys = list(meta)
                document.excluded_llm_metadata_keys = list(meta)
            set_parse_chars(span, sum(len(d.text) for d in loaded))
        documents.extend(loaded)
    return documents


class LlamaIndexIngestInstrumentor(BaseInstrumentor):
    """Registers the span handler on the global LlamaIndex dispatcher (idempotent)."""

    _handler: _RunHandler | None = None

    def instrumentation_dependencies(self) -> Collection[str]:
        """The LlamaIndex versions this extra is pinned to."""
        return ("llama-index-core >= 0.12, < 0.15",)

    def _instrument(self, **kwargs: Any) -> None:
        config = kwargs.get("config")
        cfg = config if isinstance(config, Config) else Config.from_env()
        handler = _RunHandler()
        handler._deterministic = cfg.deterministic_ids
        get_dispatcher().add_span_handler(handler)
        self._handler = handler

    def _uninstrument(self, **kwargs: Any) -> None:
        if self._handler is not None:
            handlers = get_dispatcher().span_handlers
            if self._handler in handlers:
                handlers.remove(self._handler)
            self._handler = None
