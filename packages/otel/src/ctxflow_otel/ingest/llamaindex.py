"""LlamaIndex ingestion extra (`ctxflow-otel[llamaindex]`, llama-index-core 0.14.x).

Two levels, one stamping core.

Level 0 (`init()` / `ctxflow-instrument`, no code). One span handler on the global instrumentation
dispatcher of `llama_index.core.instrumentation`. `TransformComponent` is a `DispatcherSpanMixin`,
so every `NodeParser.__call__` is a dispatcher span; when it exits, the handler gets the parser
(`instance`) and its output nodes (`result`, a mutable list, before any embedding) and stamps C1
there and, in deterministic mode, replaces the ids (C2). Nothing is patched and
`pipeline.transformations` is never touched. Covered: `IngestionPipeline.run`,
`run_transformations`, `VectorStoreIndex.from_documents` (with or without `transformations=`),
`index.insert`, chained parsers, `HierarchicalNodeParser`, custom `NodeParser` subclasses and
parsers created before `init()`.

Spans: `IngestionPipeline.run/arun` -> `ingest.run`; each `NodeParser.__call__` -> `ingest.chunk`
(one per source); `BaseEmbedding.get_text_embedding_batch` -> `ingest.embed`; `ingest.upsert` runs
from the exit of the last transformation to the end of the run (vector store write, docstore).
`BaseEmbedding.__call__` also records `ctxflow.embed_model` in the chunk metadata.

Not covered at level 0: `IngestionPipeline.arun` (`NodeParser.acall` is not a dispatcher span, so
no C1/ids; the run and embed spans still appear) and `num_workers > 1` (the work happens in other
processes). Both are covered by level 1. A persisted `IngestionCache` is keyed without the source
version at level 0: use level 1 (or a document-level version) if the version changes between runs.

Level 1 (explicit, one line). `ctxflow_transformations(transformations)` returns a new list with a
`CtxflowChunkMetadata` stage after each `NodeParser`. The stage is a picklable
`TransformComponent` that uses the same stamping core, so it works under `arun` and
`num_workers > 1`; its fields (chunker version, source version, deterministic flag) are part of
the `IngestionPipeline` cache key. The real parsers are untouched. With both levels active a stage
skips nodes that are already stamped (the setting of whoever stamped first wins).

Identity (C1). `source_id`: `ctxflow.source_id` metadata, else the path of `file_path` relative to
`CTXFLOW_SOURCE_ROOT` (extension dropped; never the absolute path), else the document id.
`source_version` lives on the chunk only: `ctxflow.source_version` metadata, else `source_version()`
(context manager), else `CTXFLOW_SOURCE_VERSION`, else `h:<12 hex>` of the content hash (with a
one-time warning). `source_hash`: metadata, else sha256 of the document text (level 0) or of the
chunk texts (level 1). C1 keys are hidden from embedding models and LLMs through the chunk's own
`excluded_embed_metadata_keys` / `excluded_llm_metadata_keys` (copies; the user's Document is never
mutated).

Ids (C2, deterministic mode): `uuid5(NS, source_id|source_version|chunker_version|ordinal)` where
the ordinal is the position among the chunks of the same `source_id` in one parser call (all pages
of a source together). With chained parsers the chunker version is composed with `/`
(`llamaindex-markdown/llamaindex-sentence-512-50`). All relationships (previous, next, parent,
child) inside the produced set are rewritten, so none is left dangling.

Spans carry ids, hashes and lengths only, never chunk text.
"""

import inspect
import logging
import os
import threading
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import (
    CHUNKER_VERSION,
    CHUNKS_COUNT,
    EMBED_MODEL,
    ID_MODE,
    INGEST_CHUNK_SPAN,
    INGEST_EMBED_SPAN,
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
from llama_index.core.schema import BaseNode, RelatedNodeInfo, TransformComponent
from opentelemetry import context, trace
from opentelemetry.trace import Span
from pydantic import PrivateAttr

from ctxflow_otel.config import Config
from ctxflow_otel.ingest.common import (
    ChunkSource,
    chunk_id,
    chunk_metadata,
    current_source_version,
    fallback_source_version,
    ingest_span,
    ingest_tracer,
    set_chunks,
    set_parse_chars,
    sha256_hex,
    warn_unversioned,
)

__all__ = [
    "SOURCE_ROOT_ENV",
    "CtxflowChunkMetadata",
    "ctxflow_transformations",
    "load_documents",
    "stamp_chunks",
]

SOURCE_ROOT_ENV: Final = "CTXFLOW_SOURCE_ROOT"
_log = logging.getLogger(__name__)
_CALL_SUFFIXES: Final = (".__call__", ".acall")


# --- Stamping core (shared by the dispatcher handler and the explicit stage) ----------------------


@dataclass(frozen=True, slots=True)
class Stamped:
    """What `stamp_chunks` did for one source: its C1 identity, chunker version and final ids."""

    source: ChunkSource
    chunker_version: str
    ids: list[str] = field(default_factory=list)


def chunker_version(parser: NodeParser) -> str:
    """`llamaindex-<splitter>-<size>-<overlap>` from the parser class and its settings."""
    name = type(parser).__name__.removesuffix("Splitter").removesuffix("NodeParser").lower()
    parts = ["llamaindex", name or "parser"]
    for attr in ("chunk_size", "chunk_overlap"):
        value = getattr(parser, attr, None)
        if isinstance(value, int):
            parts.append(str(value))
    return "-".join(parts)


def _ends_with(chunker: str, tail: str) -> bool:
    """True if `chunker` ends with the `/`-separated segments `tail`."""
    return chunker == tail or chunker.endswith("/" + tail)


def _compose(prev: str | None, own: str, chain: str | None) -> str:
    """Chunker version of a node: the previous stamp, if any, followed by this parser."""
    if not prev:
        return chain or own
    if chain and chain != own:
        prefix = chain[: -len(own) - 1]
        return f"{prev}/{own}" if _ends_with(prev, prefix) else f"{prev}/{chain}"
    return f"{prev}/{own}"


def _relative_source(path: object) -> str | None:
    """`path` relative to `CTXFLOW_SOURCE_ROOT` without extension, or None."""
    root = os.environ.get(SOURCE_ROOT_ENV)
    if not root or not isinstance(path, str):
        return None
    try:
        return Path(path).relative_to(root).with_suffix("").as_posix()
    except ValueError:
        return None


def _source_id(node: BaseNode, parent: BaseNode | None) -> str:
    """The C1 `source_id` of a chunk (see the module docstring for the precedence)."""
    holders = [n for n in (node, parent) if n is not None]
    for holder in holders:
        if value := holder.metadata.get(SOURCE_ID):
            return str(value)
    for holder in holders:
        if relative := _relative_source(holder.metadata.get("file_path")):
            return relative
    return str(node.ref_doc_id or node.node_id)


def _retarget(info: RelatedNodeInfo, new_id: Mapping[str, str]) -> RelatedNodeInfo:
    target = new_id.get(info.node_id)
    return info if target is None else info.model_copy(update={"node_id": target})


def _rewrite_links(nodes: Sequence[BaseNode], new_id: Mapping[str, str]) -> None:
    """Point every relationship (single or list) that targets a renamed node at its new id."""
    if not new_id:
        return
    for node in nodes:
        rewritten: dict[Any, Any] = {}
        for rel, value in node.relationships.items():
            if isinstance(value, list):
                rewritten[rel] = [_retarget(v, new_id) for v in value]
            else:
                rewritten[rel] = _retarget(value, new_id)
        node.relationships = rewritten


def _hide(node: BaseNode, keys: Iterable[str]) -> None:
    """Keep ctxflow keys out of embedding and LLM text (new lists: nothing is shared)."""
    wanted = list(keys)
    embed, llm = node.excluded_embed_metadata_keys, node.excluded_llm_metadata_keys
    node.excluded_embed_metadata_keys = [*embed, *(k for k in wanted if k not in embed)]
    node.excluded_llm_metadata_keys = [*llm, *(k for k in wanted if k not in llm)]


def stamp_chunks(
    nodes: Sequence[BaseNode],
    own: str,
    *,
    deterministic: bool,
    version: str | None,
    inputs: Sequence[BaseNode] | None = None,
    chain: str | None = None,
) -> list[Stamped]:
    """Stamp C1 (and C2 ids) on the chunks one parser call produced, in place.

    `own` is the chunker version of the parser; `version` the ambient source version
    (`source_version()` / env) used when a chunk has none of its own. `inputs` are the nodes the
    parser received (they give the document text and metadata); `chain` is the full chunker chain
    up to this parser (explicit stage only): chunks whose chunker version already ends with it
    were stamped before and are left alone. Returns one summary per source.
    """
    todo = [
        n
        for n in nodes
        if not (chain and (cv := n.metadata.get(CHUNKER_VERSION)) and _ends_with(str(cv), chain))
    ]
    if not todo:
        return []
    parents = {n.node_id: n for n in inputs or ()}
    by_ref: dict[str, list[BaseNode]] = defaultdict(list)
    for node in todo:
        by_ref[node.ref_doc_id or node.node_id].append(node)

    source_ids: dict[str, str] = {}
    hashes: dict[str, str] = {}
    pages: dict[str, list[str]] = defaultdict(list)  # source_id -> page hashes, in order
    for ref, group in by_ref.items():
        parent = parents.get(ref)
        sid = _source_id(group[0], parent)
        given = group[0].metadata.get(SOURCE_HASH) or (parent and parent.metadata.get(SOURCE_HASH))
        text = parent.get_content() if parent else "\n".join(n.get_content() for n in group)
        source_ids[ref], hashes[ref] = sid, str(given or sha256_hex(text))
        pages[sid].append(hashes[ref])
    fallback = {sid: fallback_source_version(sha256_hex("|".join(h))) for sid, h in pages.items()}

    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    ordinal: dict[str, int] = defaultdict(int)
    renamed: dict[str, str] = {}
    summary: dict[str, Stamped] = {}
    plans: list[tuple[BaseNode, dict[str, str], str | None]] = []
    for ref, group in by_ref.items():
        sid = source_ids[ref]
        for node in group:
            explicit = node.metadata.get(SOURCE_VERSION) or version
            if not explicit:
                warn_unversioned(sid)
            ver = str(explicit or fallback[sid])
            chunker = _compose(node.metadata.get(CHUNKER_VERSION), own, chain)
            source = ChunkSource(sid, ver, hashes[ref])
            new: str | None = None
            if deterministic:
                new = chunk_id(sid, ver, chunker, ordinal[sid])
                ordinal[sid] += 1
                renamed[node.node_id] = new
            plans.append((node, chunk_metadata(source, chunker, id_mode=mode), new))
            summary.setdefault(sid, Stamped(source, chunker)).ids.append(new or node.node_id)

    _rewrite_links(todo, renamed)
    for node, meta, new in plans:
        node.metadata = {**node.metadata, **meta}
        _hide(node, meta)
        if new is not None:
            node.id_ = new
    return list(summary.values())


def _emit_chunk_spans(
    stamped: Sequence[Stamped], deterministic: bool, start_ns: int | None
) -> None:
    """One `ingest.chunk` span per source, with C1/C2 attributes and the chunk ids."""
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    for item in stamped:
        with ingest_span(
            INGEST_CHUNK_SPAN,
            item.source,
            chunker_version=item.chunker_version,
            id_mode=mode,
            start_time=start_ns,
        ) as span:
            set_chunks(span, item.ids)


# --- Level 1: explicit stage ----------------------------------------------------------------------


class CtxflowChunkMetadata(TransformComponent):
    """Stage placed after a `NodeParser` that stamps C1 (and C2 ids) on the parser's chunks.

    Build it with `ctxflow_transformations`. Its fields take part in the pipeline cache key, so a
    new version or another chunker never reuses cached chunks. It is picklable (multiprocessing).
    """

    parser_chunker: str
    chain: str
    source_version: str | None = None
    deterministic: bool = False

    def _stamp(self, nodes: Sequence[BaseNode]) -> Sequence[BaseNode]:
        stamped = stamp_chunks(
            nodes,
            self.parser_chunker,
            deterministic=self.deterministic,
            version=self.source_version,
            chain=self.chain,
        )
        _emit_chunk_spans(stamped, self.deterministic, None)
        return nodes

    def __call__(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        return self._stamp(nodes)

    async def acall(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        return self._stamp(nodes)


def ctxflow_transformations(
    transformations: Sequence[TransformComponent],
    *,
    source_version: str | None = None,
    deterministic: bool | None = None,
) -> list[TransformComponent]:
    """Return a new list with a C1/C2 stage after every `NodeParser` (the input is not changed).

    `source_version` defaults to `source_version()` / `CTXFLOW_SOURCE_VERSION` at this call (it is
    part of the cache key); `deterministic` defaults to `CTXFLOW_DETERMINISTIC_IDS`. Use it for
    `IngestionPipeline.arun` and `num_workers > 1`, which level 0 does not cover.
    """
    version = source_version or current_source_version()
    det = Config.from_env().deterministic_ids if deterministic is None else deterministic
    out: list[TransformComponent] = []
    segments: list[str] = []
    for step in transformations:
        out.append(step)
        if isinstance(step, NodeParser):
            segments.append(chunker_version(step))
            out.append(
                CtxflowChunkMetadata(
                    parser_chunker=segments[-1],
                    chain="/".join(segments),
                    source_version=version,
                    deterministic=det,
                )
            )
    return out


# --- Level 0: dispatcher span handler -------------------------------------------------------------


@dataclass(slots=True)
class _RunState:
    """One open `IngestionPipeline.run/arun`: its span, activation tokens and the pipeline."""

    pipeline: IngestionPipeline
    span: Span
    token: object
    run_token: Token[Any] | None = None
    upsert: Span | None = None
    upsert_token: object | None = None

    def open_upsert(self, nodes: Sequence[BaseNode]) -> None:
        """Start `ingest.upsert` for the nodes the vector store receives (those with embeddings)."""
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


@dataclass(slots=True)
class _OpenSpan:
    """What the handler keeps per open dispatcher span it cares about."""

    kind: str  # "run" | "chunk" | "embed"
    start_ns: int = 0
    run: _RunState | None = None
    span: Span | None = None
    token: object | None = None


_current_run: ContextVar[_RunState | None] = ContextVar("ctxflow_ingest_run", default=None)


class _IngestHandler(BaseSpanHandler[BaseSpan]):
    """The only moving part of level 0 (see the module docstring). Stateless but for `_open`."""

    _deterministic: bool = PrivateAttr(default=False)
    _open: dict[str, _OpenSpan] = PrivateAttr(default_factory=dict)
    _guard: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @classmethod
    def class_name(cls) -> str:
        """Class name."""
        return "CtxflowIngestSpanHandler"

    # -- dispatcher entry points (never raise into the user's ingestion) --

    def new_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        parent_span_id: str | None = None,
        tags: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        try:
            self._enter(id_, instance)
        except Exception:
            _log.warning("ctxflow ingest: could not open a span", exc_info=True)
        return None  # the dispatcher must not track it: we keep our own map

    def prepare_to_exit_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        result: Any | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        try:
            self._exit(id_, bound_args, instance, result, None)
        except Exception:
            _log.warning("ctxflow ingest: could not process a span", exc_info=True)
        return None

    def prepare_to_drop_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        err: BaseException | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        try:
            self._exit(id_, bound_args, instance, None, err)
        except Exception:
            _log.warning("ctxflow ingest: could not drop a span", exc_info=True)
        return None

    # -- logic --

    def _enter(self, id_: str, instance: Any | None) -> None:
        name = id_.split("-", 1)[0]
        record: _OpenSpan | None = None
        if isinstance(instance, IngestionPipeline) and name.endswith((".run", ".arun")):
            mode = IdMode.DETERMINISTIC if self._deterministic else IdMode.DEFAULT
            span = ingest_tracer().start_span(INGEST_RUN_SPAN, attributes={ID_MODE: mode.value})
            state = _RunState(instance, span, context.attach(trace.set_span_in_context(span)))
            state.run_token = _current_run.set(state)
            record = _OpenSpan("run", run=state)
        elif isinstance(instance, NodeParser) and name.endswith(".__call__"):
            record = _OpenSpan("chunk", start_ns=time.time_ns())
        elif isinstance(instance, BaseEmbedding) and name.endswith(
            (".get_text_embedding_batch", ".aget_text_embedding_batch")
        ):
            span = ingest_tracer().start_span(
                INGEST_EMBED_SPAN, attributes={EMBED_MODEL: instance.model_name}
            )
            token = context.attach(trace.set_span_in_context(span))
            record = _OpenSpan("embed", span=span, token=token)
        if record is not None:
            with self._guard:
                self._open[id_] = record

    def _exit(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None,
        result: Any | None,
        error: BaseException | None,
    ) -> None:
        with self._guard:
            record = self._open.pop(id_, None)
        if record is not None and record.kind == "run" and record.run is not None:
            self._end_run(record.run, error)
        elif record is not None and record.kind == "embed" and record.span is not None:
            if record.token is not None:
                context.detach(record.token)  # type: ignore[arg-type]
            if error is not None:
                record.span.record_exception(error)
                record.span.set_status(trace.Status(trace.StatusCode.ERROR))
            elif isinstance(result, Sequence):
                record.span.set_attribute(CHUNKS_COUNT, len(result))
            record.span.end()
        if error is not None or not isinstance(result, list):
            return
        name = id_.split("-", 1)[0]
        if not (isinstance(instance, TransformComponent) and name.endswith(_CALL_SUFFIXES)):
            return
        if isinstance(instance, NodeParser) and name.endswith(".__call__"):
            inputs = bound_args.arguments.get("nodes")
            stamped = stamp_chunks(
                result,
                chunker_version(instance),
                deterministic=self._deterministic,
                version=current_source_version(),
                inputs=inputs if isinstance(inputs, Sequence) else None,
            )
            start = record.start_ns if record is not None else None
            _emit_chunk_spans(stamped, self._deterministic, start)
        elif isinstance(instance, BaseEmbedding):
            for node in result:
                if isinstance(node, BaseNode) and SOURCE_ID in node.metadata:
                    node.metadata = {**node.metadata, EMBED_MODEL: instance.model_name}
                    _hide(node, [EMBED_MODEL])
        run = _current_run.get()
        if run is not None and run.upsert is None:
            steps = run.pipeline.transformations
            if steps and steps[-1] is instance:
                run.open_upsert(result)

    @staticmethod
    def _end_run(state: _RunState, error: BaseException | None) -> None:
        if state.run_token is not None:
            try:
                _current_run.reset(state.run_token)
            except ValueError:  # exited in another context (cancelled task): just clear it
                _current_run.set(None)
        state.end(error)


def install_handler(deterministic: bool) -> BaseSpanHandler[BaseSpan]:
    """Register the handler on the global LlamaIndex dispatcher and return it."""
    handler = _IngestHandler()
    handler._deterministic = deterministic
    get_dispatcher().add_span_handler(handler)
    return handler


def uninstall_handler(handler: BaseSpanHandler[BaseSpan]) -> None:
    """Remove a handler returned by `install_handler` (no-op if it is gone)."""
    handlers = get_dispatcher().span_handlers
    if handler in handlers:
        handlers.remove(handler)


# --- Reading files --------------------------------------------------------------------------------


def _visible_files(base: Path) -> list[Path]:
    """Files under `base`, sorted, skipping anything inside a hidden (dot) file or directory."""
    return sorted(
        p
        for p in base.rglob("*")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(base).parts)
    )


def load_documents(root: str | Path, **reader_kwargs: Any) -> list[Document]:
    """Read the files under `root` with `SimpleDirectoryReader`, ready for an ingestion pipeline.

    Each document gets `ctxflow.source_id` (path relative to `root`, extension dropped) and
    `ctxflow.source_hash` (sha256 of the file bytes) in its metadata. The source version is not
    put on the document (it would change `Document.hash` and re-embed on upserts): set it with
    `source_version()` or `CTXFLOW_SOURCE_VERSION`. The document id is the `source_id` (one
    document per file) or `source_id#i` (several, e.g. PDF pages), so re-reads keep their ids.
    Hidden files are skipped. One `ingest.parse` span per file records the parsed text length
    (never the text). Extra keyword arguments go to the reader; a `file_metadata` callable among
    them is still called and merged (the ctxflow keys win).
    """
    base = Path(root)
    user_metadata = reader_kwargs.pop("file_metadata", None)
    documents: list[Document] = []
    for file in _visible_files(base):
        source_id = file.relative_to(base).with_suffix("").as_posix()
        meta = {SOURCE_ID: source_id, SOURCE_HASH: sha256_hex(file.read_bytes())}

        def file_metadata(path: str, extra: dict[str, str] = meta) -> dict[str, Any]:
            return {**(user_metadata(path) if user_metadata else {}), **extra}

        with ingest_span(INGEST_PARSE_SPAN, attributes={SOURCE_ID: source_id}) as span:
            reader = SimpleDirectoryReader(
                input_files=[str(file)], file_metadata=file_metadata, **reader_kwargs
            )
            loaded = reader.load_data()
            for i, document in enumerate(loaded):
                document.id_ = source_id if len(loaded) == 1 else f"{source_id}#{i}"
                document.excluded_embed_metadata_keys = [
                    *document.excluded_embed_metadata_keys,
                    *meta,
                ]
                document.excluded_llm_metadata_keys = [
                    *document.excluded_llm_metadata_keys,
                    *meta,
                ]
            set_parse_chars(span, sum(len(d.text) for d in loaded))
        documents.extend(loaded)
    return documents
