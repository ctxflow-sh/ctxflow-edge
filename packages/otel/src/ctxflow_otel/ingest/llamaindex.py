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
(one per source); `BaseEmbedding.get_text_embedding_batch` -> `ingest.embed` (only inside a run,
a pipeline embed stage or an index insert/build, not for other embedding calls);
`ingest.upsert` runs
from the exit of the last transformation to the end of the run (vector store write, docstore).
`BaseEmbedding.__call__` also records `ctxflow.embed_model` in the chunk metadata.

Direct vector store writes (level 0). `add` and `async_add` of every `BasePydanticVectorStore`
subclass (also those defined after `init()`, and `VectorStore` subclasses loaded before it) are
wrapped, so an app that builds its own nodes and calls `vector_store.add(nodes)` (or goes through
`VectorStoreIndex.insert/insert_nodes`) reports its index writes too: one `ingest.upsert` span per
source, with the chunk ids and text hashes of the nodes that carry an embedding and the C1 keys the
nodes already hold (`ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version`,
`id_mode`, `embed_model`, `source_title`; metadata of the chunk, else of its document).
`source_id` falls back to `file_path` relative to `CTXFLOW_SOURCE_ROOT`, else the `ref_doc_id`;
`source_version` to `source_version()` /
`CTXFLOW_SOURCE_VERSION`. Without those, the span carries no version or hash. Nodes with no
identity at all give a span with ids and hashes only. Rule against double reporting: inside
`IngestionPipeline.run/arun` the run's own `ingest.upsert` is the report, so a write that finds it
open adds none (a run whose last stage was not observed, for example `num_workers > 1`, has none
open and the write span is parented to the run); a write nested in another reported write
(`async_add` calling `add`, also through `run_in_executor`, found by the same store and the same
`nodes` list) adds none either. A run with no `vector_store` writes nothing and has no
`ingest.upsert`: the later `VectorStoreIndex(nodes)` or `store.add` is the only report. The span
ends when the write does (an awaitable result is awaited first). A missing `source_version` or
`source_hash` is not invented: the span says only what the nodes say (the ambient
`source_version()` counts).

Direct vector store deletes (level 0). `delete`, `adelete`, `delete_nodes` and `adelete_nodes`
of the same store classes give `ingest.delete` spans (a call nested in another reported delete,
such as `adelete` calling `delete`, adds none; the span ends when the call does). A store only
gets a `ref_doc_id` or chunk ids, and one `ref_doc_id` is only ONE LlamaIndex document, while a
`ctxflow.source_id` can span several, so the wrappers only ever name chunks, never a whole
source. The SDK remembers, per process, the chunk ids of every chunk with an embedding that went
through a vector store write (and their `source_id` and `ref_doc_id`). `delete(ref_doc_id)` emits
the chunk ids it remembers for that document in `ctxflow.chunks.ids`; `delete_nodes(node_ids)`
emits the ids it remembers; both group by source id and add `ctxflow.source_id` when known (the
ids as stored, the same form `ingest.upsert` used). A successful delete forgets those chunks.
Not named, so NO span and one warning per kind of call (use `delete_span`): a `ref_doc_id` or
ids this process never wrote (a job that only deletes), `delete_nodes(filters=...)` (which
chunks match is not known), ids together with filters, and `clear`/`aclear` (the whole index).
The ref_doc_id is never used as the source id. The memory is bounded: the most recent 100,000
chunk ids (and the documents they belong to); older ones count as unknown.

Worker processes (`num_workers > 1`, level 1): the stage is pickled to each worker together with the
trace context of the run span (a private field of the stage, set when the run starts). Unpickling
it in a worker starts the SDK there (`ctxflow_otel.workers`) and joins that context, so the
`ingest.chunk` spans made in the worker are exported from it with the run as their parent. In a
worker the stage is the only reporter of chunks (level 0 skips the parsers there).

Not covered at level 0: `IngestionPipeline.arun` (`NodeParser.acall` is not a dispatcher span, so
no C1/ids; the run and embed spans still appear), `num_workers > 1` (the work happens in other
processes) and calling `parser.get_nodes_from_documents(docs)` directly (it is not a dispatcher
span; `parser(docs)` is). Use level 1 for the first two; call `parser(docs)` for the third. ANY
`IngestionCache`, including the default in-memory one of each pipeline, keeps the chunks (and the
source version) of its first run at level 0, because the cache key knows nothing about the
version: use level 1 when the version changes while a cache lives. `ingest.embed` has no
`ctxflow.chunks.ids`: `get_text_embedding_batch` receives the texts, not the nodes. A span the
app starts inside a parser (a pipeline step or a turn) does not nest under `ingest.chunk`: that
span is made after the parser returns, one per source, with a back-dated start, and is never
current.

Level 1 (explicit, one line). `ctxflow_transformations(transformations)` returns a new list with a
`CtxflowChunkMetadata` stage after each `NodeParser`. The stage is a picklable
`TransformComponent` that uses the same stamping core, so it works under `arun` and
`num_workers > 1`; its fields (chunker version, source version, deterministic flag) are part of
the `IngestionPipeline` cache key. The real parsers are untouched. With both levels active, the
level-0 handler does not stamp (and emits no `ingest.chunk`) for a pipeline that contains the stage:
the stage does. A stage skips chunks that are already stamped with its version (and deterministic
ids, if it asks for them), and stamps again (without repeating the chunker chain) a stale cached
output of another version.

Identity (C1). `source_id`: `ctxflow.source_id` metadata, else the path of `file_path` relative to
`CTXFLOW_SOURCE_ROOT` (extension kept; never the absolute path), else the document id (a
warning if it is random and ids are deterministic). The chunk's document (its `ref_doc_id`
metadata) is consulted when the chunk has no metadata of its own (`include_metadata=False`).
`source_version` lives on the chunk only: `ctxflow.source_version` metadata, else
`source_version()` (context manager), else `CTXFLOW_SOURCE_VERSION`, else `h:<12 hex>` of the
content hash (one-time warning; content-derived, not a corpus version, and it can differ between
levels). `source_hash`: metadata, else the sha256 of the document text (level 0) or of the chunk
texts (level 1). `source_title` (optional): `ctxflow.source_title` metadata of the chunk, else of
its document; text of 1 to 256 characters (an invalid value is ignored, with a warning). It is
never part of an id, a hash or the chunker version.
C1 keys are hidden from embedding models and LLMs through the chunk's own
`excluded_embed_metadata_keys` / `excluded_llm_metadata_keys` (copies; the user's Document is
never mutated).

Ids (C2, deterministic mode): `uuid5(NS, source_id|source_version|chunker_version|ordinal)`.
If the document id is stable (not a canonical uuid4: `load_documents`, or the user's `id_`), the
ordinal is `<ref_doc_id>:<i>`, `i` being the chunk position within that document (all its chunks,
also when only some are restamped; for chained parsers, within the document the parser received),
so pages inserted one by one, split across workers or re-ingested after one changed page never
collide. If the document id is random (canonical uuid4; a uuid4 the user stored counts as random,
which is harmless) the ordinal is content-based: `h:<16 hex of the sha256 of the document's chunk
texts>:<k>:<i>`, `k` being how many documents with that same content came before in the call
(identical pages of one source stay apart) and `i` the position in the document. It is stable
across runs and does not depend on the call, so one-by-one inserts and workers never collide.
Limit: two identical pages with random ids of one source that land in different workers (or
calls) share `k=0` and collide; give them stable ids. Chunker version: `llamaindex-<kind>-<10
hex>`, a hash of the parser's serialized config (see `chunker_version`), composed with `/` for
chained parsers (`llamaindex-markdown-<h>/llamaindex-sentence-<h>`). `source_hash` on a restamp
is the one already stamped on the chunk (the cache key guarantees the same input). All
relationships (previous, next, parent, child) inside the produced set are rewritten, so none is
left dangling.

Spans carry ids, hashes and lengths only, never chunk text.
"""

import functools
import inspect
import json
import logging
import multiprocessing
import sys
import threading
import time
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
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
    INGEST_DELETE_SPAN,
    INGEST_EMBED_SPAN,
    INGEST_PARSE_SPAN,
    INGEST_RUN_SPAN,
    INGEST_UPSERT_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_MODIFIED_AT,
    SOURCE_TITLE,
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
from llama_index.core.schema import BaseNode, MetadataMode, RelatedNodeInfo, TransformComponent
from llama_index.core.vector_stores.types import (
    BasePydanticVectorStore,
    VectorStore,
)
from opentelemetry import trace
from opentelemetry.trace import Span
from pydantic import BaseModel, PrivateAttr

from ctxflow_otel.config import Config
from ctxflow_otel.identity import _clean_title
from ctxflow_otel.ingest.common import (
    CHUNK_OWNED_KEYS,
    SOURCE_ROOT_ENV,
    ChunkSource,
    chunk_id,
    chunk_metadata,
    chunk_text_hashes,
    current_source_version,
    declared_modified_at,
    declared_title,
    ingest_operation,
    ingest_span,
    ingest_tracer,
    is_random_id,
    nonempty,
    relative_source,
    set_chunks,
    set_parse_chars,
    sha256_hex,
    source_hash,
    source_modified_at,
    source_read_attributes,
    source_version,
    unversioned_label,
    warn_once,
    warn_unversioned,
)
from ctxflow_otel.workers import ensure_worker_sdk, parent_carrier

__all__ = [
    "SOURCE_ROOT_ENV",
    "CtxflowChunkMetadata",
    "ctxflow_transformations",
    "load_documents",
    "source_modified_at",
    "source_version",
    "stamp_chunks",
]

_log = logging.getLogger(__name__)
_CALL_SUFFIXES: Final = (".__call__", ".acall")


# --- Stamping core (shared by the dispatcher handler and the explicit stage) ----------------------


@dataclass(frozen=True, slots=True)
class Stamped:
    """What `stamp_chunks` did for one source: its C1 identity, chunker version and final ids."""

    source: ChunkSource
    chunker_version: str
    ids: list[str] = field(default_factory=list)
    hashes: list[str] = field(default_factory=list)  # text hash of each chunk, same order as ids


_DROPPED_CONFIG_KEYS: Final = frozenset({"id_func", "callback_manager", "callbacks", "class_name"})
_CALLABLE_ATTRS: Final = (
    "_tokenizer",
    "tokenizer",
    "chunking_tokenizer_fn",
    "_chunking_tokenizer_fn",
)


def _callable_name(fn: object) -> str:
    module = getattr(fn, "__module__", "") or ""
    return f"{module}.{getattr(fn, '__qualname__', type(fn).__qualname__)}"


def _clean_config(value: Any) -> Any:
    """Deterministic, JSON-ready view of a parser config: no callbacks or id functions.

    An embedding model counts by its `model_name` only (its other fields do not move boundaries).
    """
    if isinstance(value, Mapping):
        if "model_name" in value and "embed_batch_size" in value:
            return {"model_name": value["model_name"]}
        return {
            str(k): _clean_config(v)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
            if k not in _DROPPED_CONFIG_KEYS
        }
    if isinstance(value, list | tuple):
        return [_clean_config(v) for v in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return type(value).__qualname__  # never a repr: it can carry a memory address


def _docling_chunker(parser: NodeParser) -> object | None:
    """The Docling chunker of a `DoclingNodeParser`-like parser (duck-typed: no docling import)."""
    chunker = getattr(parser, "chunker", None)
    module = type(chunker).__module__ if chunker is not None else ""
    return chunker if module.startswith("docling_core.") else None


def _tokenizer_identity(tokenizer: Any) -> dict[str, Any]:
    """Class, `max_tokens` and model of a Docling chunker's tokenizer (HF `name_or_path`, tiktoken
    `name`); a tokenizer with neither counts by class only, with a one-time warning."""
    inner = getattr(tokenizer, "tokenizer", None)
    model = next(
        (
            str(v)
            for attr in ("name_or_path", "name")
            if (v := getattr(inner, attr, None)) is not None
        ),
        None,
    )
    if model is None:
        warn_once(
            "docling-tokenizer",
            "Cannot read the model of Docling tokenizer %s: chunk ids will not change if you "
            "switch its model",
            type(tokenizer).__qualname__,
        )
    return {
        "class": type(tokenizer).__qualname__,
        "max_tokens": getattr(tokenizer, "max_tokens", None),
        "model": model,
    }


def _docling_chunker_config(chunker: Any) -> dict[str, Any]:
    """Every field that shapes a Docling chunker's chunks (`max_tokens`, `merge_peers`, ...).

    The tokenizer counts by its class, `max_tokens` and model name; other objects by class name.
    """
    config: dict[str, Any] = {"class": f"{type(chunker).__module__}.{type(chunker).__qualname__}"}
    for name in sorted(type(chunker).model_fields):
        value = getattr(chunker, name)
        if name == "tokenizer":
            config[name] = _tokenizer_identity(value)
        elif isinstance(value, BaseModel):
            config[name] = {
                "class": type(value).__qualname__,
                "fields": _clean_config(value.model_dump(exclude_none=True)),
            }
        else:
            config[name] = _clean_config(value)
    return config


def chunker_version(parser: NodeParser) -> str:
    """`llamaindex-<kind>-<hash>`: parser kind plus a hash of everything that shapes its chunks.

    The hash covers the parser's serialized config (`to_dict()`: sizes, overlap, separators,
    regexes, window, thresholds, nested parsers, `include_metadata`...) minus callbacks and
    `id_func`, the parser's class and the names of its tokenizer functions. For a semantic
    splitter the embedding model counts by its `model_name`. Same config, same version, in any
    process.
    """
    kind = type(parser).__name__.removesuffix("Splitter").removesuffix("NodeParser").lower()
    config = _clean_config(parser.to_dict())
    docling = _docling_chunker(parser)
    if docling is not None:
        kind = f"{kind}-{type(docling).__name__.removesuffix('Chunker').lower()}"
        config["chunker"] = _docling_chunker_config(docling)
    payload = {
        "class": f"{type(parser).__module__}.{type(parser).__qualname__}",
        "config": config,
        "callables": {
            a: _callable_name(getattr(parser, a)) for a in _CALLABLE_ATTRS if hasattr(parser, a)
        },
    }
    digest = sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":")))[:10]
    return f"llamaindex-{kind or 'parser'}-{digest}"


def _ends_with(chunker: str, tail: str) -> bool:
    """True if `chunker` ends with the `/`-separated segments `tail`."""
    return chunker == tail or chunker.endswith("/" + tail)


def _compose(prev: str | None, own: str, chain: str | None, restamp: bool) -> str:
    """Chunker version of a node: the previous stamp, if any, followed by this parser.

    A node that is already stamped for `chain` (`restamp`) keeps its chunker version.
    """
    if not prev:
        return chain or own
    if restamp:
        return prev
    if chain and chain != own:
        prefix = chain[: -len(own) - 1]
        return f"{prev}/{own}" if _ends_with(prev, prefix) else f"{prev}/{chain}"
    return f"{prev}/{own}"


def _doc_meta(node: BaseNode, parent: BaseNode | None) -> Mapping[str, Any]:
    """Metadata of the document a chunk came from (also when `include_metadata=False`)."""
    if parent is not None:
        return parent.metadata
    source = node.source_node
    return source.metadata if source is not None else {}


def _source_id(node: BaseNode, doc_meta: Mapping[str, Any], ref: str) -> str:
    """The C1 `source_id` of a chunk (see the module docstring for the precedence)."""
    for meta in (node.metadata, doc_meta):
        if value := nonempty(meta.get(SOURCE_ID)):
            return value
    for meta in (node.metadata, doc_meta):
        if relative := relative_source(meta.get("file_path")):
            return relative
    return ref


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
    (`source_version()` / env) used when neither the chunk nor its document has one. `inputs` are
    the nodes the parser received (document text and metadata); `chain` is the full chunker chain
    up to this parser (explicit stage only): chunks already stamped for it with the same version
    and id mode are left alone, stale ones (a cached output of another version) are stamped
    again. Returns one summary per source.

    Ids (deterministic): a document with a stable id numbers its chunks itself
    (`<ref_doc_id>:<i>`); a document with a random id uses a content ordinal
    `h:<page hash>:<k>:<i>` (see the module docstring). `i` is the position among ALL the chunks of
    the document in `nodes`, also when only some of them are stamped (restamp). `source_hash` is
    the metadata value, else (carried from the first stamp on a restamp) the hash of the document
    text (level 0) or of its chunk texts (level 1).
    """
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    parents = {n.node_id: n for n in inputs or ()}
    # Provenance stamped on the nodes the parser received, per document: a later parser with
    # `include_metadata=False` copies none of it to its output.
    prior: dict[str, Mapping[str, Any]] = {}
    for received in inputs or ():
        if received.metadata.get(CHUNKER_VERSION):
            prior.setdefault(received.ref_doc_id or received.node_id, received.metadata)
    all_by_ref: dict[str, list[BaseNode]] = defaultdict(list)
    for node in nodes:
        all_by_ref[node.ref_doc_id or node.node_id].append(node)
    position = {id(n): i for group in all_by_ref.values() for i, n in enumerate(group)}
    page_hash: dict[str, str] = {}
    occurrence: dict[str, int] = {}
    seen_pages: dict[tuple[str, str], int] = defaultdict(int)  # per source, not per batch
    for ref, group in all_by_ref.items():
        page_hash[ref] = digest = source_hash("\n".join(n.get_content() for n in group))
        page_sid = _source_id(group[0], _doc_meta(group[0], parents.get(ref)), ref)
        occurrence[ref] = seen_pages[(page_sid, digest)]
        seen_pages[(page_sid, digest)] += 1

    todo: list[BaseNode] = []
    restamped: set[str] = set()
    for node in nodes:
        cv = node.metadata.get(CHUNKER_VERSION)
        if not (chain and cv and _ends_with(str(cv), chain)):
            todo.append(node)
            continue
        ref = node.ref_doc_id or node.node_id
        expected = nonempty(_doc_meta(node, parents.get(ref)).get(SOURCE_VERSION)) or version
        upgrade = deterministic and node.metadata.get(ID_MODE) != mode.value
        if upgrade or (expected and node.metadata.get(SOURCE_VERSION) != expected):
            todo.append(node)
            restamped.add(node.node_id)
    if not todo:
        return []
    by_ref: dict[str, list[BaseNode]] = defaultdict(list)
    for node in todo:
        by_ref[node.ref_doc_id or node.node_id].append(node)

    metas: dict[str, Mapping[str, Any]] = {}
    source_ids: dict[str, str] = {}
    hashes: dict[str, str] = {}
    titles: dict[str, str | None] = {}
    pages: dict[str, list[str]] = defaultdict(list)  # source_id -> page hashes, in order
    for ref, group in by_ref.items():
        parent = parents.get(ref)
        metas[ref] = dmeta = _doc_meta(group[0], parent)
        sid = _source_id(group[0], dmeta, ref)
        if sid == ref and deterministic and is_random_id(ref):
            warn_once(
                "random-source",
                "Deterministic ids need a stable source id, but %s only has a random document id. "
                "Set `ctxflow.source_id` in the metadata, `CTXFLOW_SOURCE_ROOT` or `id_=`",
                ref,
            )
        # the chunk's own value is the one stamped before (restamp): kept, so it stays the same
        given = (
            nonempty(group[0].metadata.get(SOURCE_HASH))
            or nonempty(prior.get(ref, {}).get(SOURCE_HASH))
            or nonempty(dmeta.get(SOURCE_HASH))
        )
        text = parent.get_content() if parent else "\n".join(n.get_content() for n in group)
        source_ids[ref], hashes[ref] = sid, str(given or source_hash(text))
        titles[ref] = declared_title(group[0].metadata.get(SOURCE_TITLE), dmeta.get(SOURCE_TITLE))
        pages[sid].append(hashes[ref])
    fallback = {sid: unversioned_label(h) for sid, h in pages.items()}

    renamed: dict[str, str] = {}
    summary: dict[str, Stamped] = {}
    plans: list[tuple[BaseNode, dict[str, str], str | None]] = []
    for ref, group in by_ref.items():
        sid, stable = source_ids[ref], not is_random_id(ref)
        for node in group:
            fresh = node.node_id in restamped
            known = {**prior.get(ref, {}), **node.metadata}
            det = deterministic or (
                fresh and node.metadata.get(ID_MODE) == IdMode.DETERMINISTIC.value
            )
            node_mode = IdMode.DETERMINISTIC if det else IdMode.DEFAULT
            carried = None if fresh else nonempty(known.get(SOURCE_VERSION))
            explicit = carried or nonempty(metas[ref].get(SOURCE_VERSION)) or version
            if not explicit:
                warn_unversioned(sid)
            ver = str(explicit or fallback[sid])
            chunker = _compose(known.get(CHUNKER_VERSION), own, chain, fresh)
            source = ChunkSource(sid, ver, hashes[ref], titles[ref])
            new: str | None = None
            if det:
                i = position[id(node)]
                ordinal = (
                    f"{ref}:{i}" if stable else f"h:{page_hash[ref][:16]}:{occurrence[ref]}:{i}"
                )
                new = chunk_id(sid, ver, chunker, ordinal)
                renamed[node.node_id] = new
            plans.append((node, chunk_metadata(source, chunker, id_mode=node_mode), new))
            item = summary.setdefault(sid, Stamped(source, chunker))
            item.ids.append(new or node.node_id)
            item.hashes.extend(chunk_text_hashes([_stored_text(node)]))

    _rewrite_links(todo, renamed)
    for node, meta, new in plans:
        kept = {k: v for k, v in node.metadata.items() if k not in CHUNK_OWNED_KEYS}
        node.metadata = {**kept, **meta}
        _hide(node, meta)
        if new is not None:
            node.id_ = new
    return list(summary.values())


def _stored_text(node: BaseNode) -> str:
    """The text a vector store keeps for `node` (its content without the metadata)."""
    return node.get_content(metadata_mode=MetadataMode.NONE)


def _emit_chunk_spans(
    stamped: Sequence[Stamped], deterministic: bool, start_ns: int | None
) -> None:
    """One `ingest.chunk` span per source, with C1/C2 attributes and the chunk ids."""
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    run = _current_run.get()
    for item in stamped:
        with ingest_span(
            INGEST_CHUNK_SPAN,
            item.source,
            parent=run.span if run is not None else None,
            chunker_version=item.chunker_version,
            id_mode=mode,
            start_time=start_ns,
        ) as span:
            set_chunks(span, item.ids, item.hashes)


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
    _parent: dict[str, str] = PrivateAttr(default_factory=dict)

    def __setstate__(self, state: dict[Any, Any]) -> None:
        """Unpickling in a worker process: start the SDK there and join the run that sent us."""
        super().__setstate__(state)
        # LlamaIndex rebuilds the stage from its fields only: the private carrier is read back.
        self._parent = dict((state.get("__pydantic_private__") or {}).get("_parent") or {})
        ensure_worker_sdk(self._parent)
        if multiprocessing.parent_process() is not None:
            _worker_stage.set()

    def set_parent(self, carrier: dict[str, str]) -> None:
        """The trace context a worker process gets with this stage (empty: none)."""
        self._parent = carrier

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


def _send_parent(pipeline: IngestionPipeline, carrier: dict[str, str]) -> None:
    """Give the level 1 stages of `pipeline` the trace context its worker processes join."""
    for stage in pipeline.transformations:
        if isinstance(stage, CtxflowChunkMetadata):
            stage.set_parent(carrier)


# --- Level 0: dispatcher span handler -------------------------------------------------------------


@dataclass(slots=True)
class _RunState:
    """One open `IngestionPipeline.run/arun`: its span and the pipeline.

    Our spans are never made the current span across handler callbacks: LlamaIndex calls the
    handlers in the same order on enter and on exit, so another handler (OpenInference) detaching
    after ours would restore ours as the current context for good. They are parented explicitly.
    """

    pipeline: IngestionPipeline
    span: Span
    run_token: Token[Any] | None = None
    upsert: Span | None = None

    def open_upsert(self, nodes: Sequence[BaseNode]) -> None:
        """Start `ingest.upsert` for the nodes the vector store receives (those with embeddings)."""
        span = ingest_tracer().start_span(
            INGEST_UPSERT_SPAN,
            context=trace.set_span_in_context(self.span),
            attributes=ingest_operation(INGEST_UPSERT_SPAN),
        )
        written = [n for n in nodes if n.embedding is not None]
        set_chunks(
            span, [n.node_id for n in written], chunk_text_hashes(_stored_text(n) for n in written)
        )
        self.upsert = span

    def end(self, error: BaseException | None) -> None:
        """End `ingest.upsert` (if open) and `ingest.run`; an error marks both."""
        for span in (self.upsert, self.span):
            if span is None:
                continue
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


_EMBED_CALLERS: Final = frozenset({"embed_nodes", "async_embed_nodes"})
_EMBED_STAGE_CALLS: Final = frozenset({"BaseEmbedding.__call__", "BaseEmbedding.acall"})


def _in_ingest_scope(depth: int = 25) -> bool:
    """True if an embedding batch belongs to ingestion: inside a pipeline run, a pipeline embed
    stage (`BaseEmbedding.__call__/acall`) or an index insert/build (`embed_nodes`).

    Other callers (queries, ad-hoc embedding) get no `ingest.embed` span.
    """
    if _current_run.get() is not None:
        return True
    frame = sys._getframe(2)
    for _ in range(depth):
        code = frame.f_code
        if code.co_name in _EMBED_CALLERS and "llama_index" in code.co_filename:
            return True
        if code.co_qualname in _EMBED_STAGE_CALLS:
            return True
        if frame.f_back is None:
            return False
        frame = frame.f_back
    return False


_worker_stage = threading.Event()  # set in a worker process that received a `CtxflowChunkMetadata`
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
            span = ingest_tracer().start_span(
                INGEST_RUN_SPAN,
                attributes={**ingest_operation(INGEST_RUN_SPAN), ID_MODE: mode.value},
            )
            state = _RunState(instance, span)
            _send_parent(instance, parent_carrier(span))
            state.run_token = _current_run.set(state)
            record = _OpenSpan("run", run=state)
        elif isinstance(instance, NodeParser) and name.endswith(".__call__"):
            record = _OpenSpan("chunk", start_ns=time.time_ns())
        elif (
            isinstance(instance, BaseEmbedding)
            and name.endswith((".get_text_embedding_batch", ".aget_text_embedding_batch"))
            and _in_ingest_scope()
        ):
            run = _current_run.get()
            span = ingest_tracer().start_span(
                INGEST_EMBED_SPAN,
                context=trace.set_span_in_context(run.span) if run is not None else None,
                attributes={
                    **ingest_operation(INGEST_EMBED_SPAN),
                    EMBED_MODEL: instance.model_name,
                },
            )
            record = _OpenSpan("embed", span=span)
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
        run = _current_run.get()
        if isinstance(instance, NodeParser) and name.endswith(".__call__"):
            if _worker_stage.is_set() or (
                run is not None
                and any(isinstance(t, CtxflowChunkMetadata) for t in run.pipeline.transformations)
            ):
                return  # the explicit stage of this pipeline stamps (and reports) the chunks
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
        if run is not None and run.upsert is None:
            steps = run.pipeline.transformations
            if steps and steps[-1] is instance and run.pipeline.vector_store is not None:
                run.open_upsert(result)

    @staticmethod
    def _end_run(state: _RunState, error: BaseException | None) -> None:
        if state.run_token is not None:
            try:
                _current_run.reset(state.run_token)
            except ValueError:  # exited in another context (cancelled task): just clear it
                _current_run.set(None)
        _send_parent(state.pipeline, {})
        state.end(error)


# --- Level 0: direct vector store writes ----------------------------------------------------------

_in_write: ContextVar[bool] = ContextVar("ctxflow_ingest_in_write", default=False)
_WRAPPED_ATTR: Final = "_ctxflow_write_wrapped"
_WRITE_METHODS: Final = ("add", "async_add")
_wrapped_methods: list[tuple[type, str, Callable[..., Any]]] = []
_NOT_SET: Final = object()
_store_hook: dict[str, Any] = {}  # `saved`: the init-subclass hook before ours, while installed


def _meta_value(node: BaseNode, key: str) -> str | None:
    """`key` from the chunk's metadata, else from its document's."""
    return nonempty(node.metadata.get(key)) or nonempty(_doc_meta(node, None).get(key))


_WriteKey = tuple[
    str | None, str | None, str | None, str | None, str | None, str | None, str | None
]


def _write_key(node: BaseNode) -> _WriteKey:
    """What the node itself says about its identity: chunks with the same key share one span.

    (source_id, version, hash, chunker_version, id_mode, embed_model, title); `None` where the
    node has no value. The version is the node's own, else the ambient one (`source_version()` /
    `CTXFLOW_SOURCE_VERSION`). Nothing is computed from the batch: a version or a hash derived from
    the chunks of one call would differ between calls of the same source.
    """
    sid = _source_id(node, _doc_meta(node, None), node.ref_doc_id or "") or None
    return (
        sid,
        _meta_value(node, SOURCE_VERSION) or current_source_version(),
        _meta_value(node, SOURCE_HASH),
        _meta_value(node, CHUNKER_VERSION),
        _meta_value(node, ID_MODE),
        _meta_value(node, EMBED_MODEL),
        _clean_title(_meta_value(node, SOURCE_TITLE)),
    )


def _write_attributes(key: _WriteKey) -> dict[str, Any]:
    """The attributes the group has; a missing version or hash is left to the chunk span."""
    names = (
        SOURCE_ID,
        SOURCE_VERSION,
        SOURCE_HASH,
        CHUNKER_VERSION,
        ID_MODE,
        EMBED_MODEL,
        SOURCE_TITLE,
    )
    return {name: value for name, value in zip(names, key, strict=True) if value}


def _open_write_spans(nodes: object) -> list[Span]:
    """Start one `ingest.upsert` span per source for the chunks a vector store is about to write.

    Never raises: a failure here must not stop the user's write. Only nodes that carry an
    embedding count, as in the pipeline's own `ingest.upsert`.
    """
    spans: list[Span] = []
    try:
        if not isinstance(nodes, Sequence):
            return spans
        written = [n for n in nodes if isinstance(n, BaseNode) and n.embedding is not None]
        groups: dict[_WriteKey, list[BaseNode]] = defaultdict(list)
        for node in written:
            groups[_write_key(node)].append(node)
        run = _current_run.get()
        context = trace.set_span_in_context(run.span) if run is not None else None
        for key, group in groups.items():
            span = ingest_tracer().start_span(
                INGEST_UPSERT_SPAN,
                context=context,
                attributes={**ingest_operation(INGEST_UPSERT_SPAN), **_write_attributes(key)},
            )
            set_chunks(
                span, [n.node_id for n in group], chunk_text_hashes(_stored_text(n) for n in group)
            )
            spans.append(span)
    except Exception:
        _log.warning("ctxflow ingest: could not report a vector store write", exc_info=True)
    return spans


def _end_write_spans(spans: Sequence[Span], error: BaseException | None) -> None:
    for span in spans:
        if error is not None:
            span.record_exception(error)
            span.set_status(trace.Status(trace.StatusCode.ERROR))
        span.end()


def _write_nodes(args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> object:
    return args[0] if args else kwargs.get("nodes")


_in_flight: dict[tuple[int, int], int] = {}  # (store, nodes list) of the writes now reported
_in_flight_lock = threading.Lock()


def _flight_key(store: object, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> tuple[int, int]:
    return (id(store), id(_write_nodes(args, kwargs)))


def _reported_elsewhere(key: tuple[int, int]) -> bool:
    """True inside a reported write (context, or same store and `nodes` in another thread) or a
    run whose upsert span is open."""
    if _in_write.get():
        return True
    with _in_flight_lock:
        if key in _in_flight:
            return True
    run = _current_run.get()
    return run is not None and run.upsert is not None


def _enter_write(key: tuple[int, int]) -> Token[bool]:
    with _in_flight_lock:
        _in_flight[key] = _in_flight.get(key, 0) + 1
    return _in_write.set(True)


def _leave_write(key: tuple[int, int], token: Token[bool]) -> None:
    try:
        _in_write.reset(token)
    except ValueError:  # left in another context (cancelled task): just clear it
        _in_write.set(False)
    with _in_flight_lock:
        if _in_flight[key] <= 1:
            del _in_flight[key]
        else:
            _in_flight[key] -= 1


async def _await_reported(
    awaitable: Awaitable[Any], key: tuple[int, int], spans: Sequence[Span]
) -> Any:
    """Await the result of a write and end its spans, with the nested-write guard set."""
    token = _enter_write(key)
    try:
        result = await awaitable
    except BaseException as exc:
        _end_write_spans(spans, exc)
        raise
    finally:
        _leave_write(key, token)
    _end_write_spans(spans, None)
    return result


def _wrap_write(method: Callable[..., Any]) -> Callable[..., Any]:
    """Report `method` (a vector store `add` or `async_add`) as `ingest.upsert` spans.

    The span ends when the write does: when `method` returns, or, if it returns an awaitable (an
    `async def`, or a plain function that hands one back), when that is awaited.
    """

    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        key = _flight_key(self, args, kwargs)
        _remember_nodes(_write_nodes(args, kwargs))
        if _reported_elsewhere(key):
            return method(self, *args, **kwargs)
        spans = _open_write_spans(_write_nodes(args, kwargs))
        token = _enter_write(key)
        try:
            result = method(self, *args, **kwargs)
        except BaseException as exc:
            _end_write_spans(spans, exc)
            raise
        finally:
            _leave_write(key, token)
        if inspect.isawaitable(result):
            return _await_reported(result, key, spans)
        _end_write_spans(spans, None)
        return result

    if inspect.iscoroutinefunction(method):
        # Keep `async def` for callers that test it: the body runs on await, so guard there.
        @functools.wraps(method)
        async def awrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            key = _flight_key(self, args, kwargs)
            _remember_nodes(_write_nodes(args, kwargs))
            if _reported_elsewhere(key):
                return await method(self, *args, **kwargs)
            spans = _open_write_spans(_write_nodes(args, kwargs))
            return await _await_reported(method(self, *args, **kwargs), key, spans)

        setattr(awrapper, _WRAPPED_ATTR, True)
        return awrapper

    setattr(wrapper, _WRAPPED_ATTR, True)
    return wrapper


# --- Level 0: direct vector store deletes ---------------------------------------------------------

_in_delete: ContextVar[bool] = ContextVar("ctxflow_ingest_in_delete", default=False)
_DELETE_METHODS: Final = ("delete", "adelete", "delete_nodes", "adelete_nodes", "clear", "aclear")
_IDENTITY_CAP: Final = 100_000

# What the vector store writes of this process told about identity: each chunk id with the
# `source_id` it was reported with and its `ref_doc_id`, and each `ref_doc_id` with its chunk ids.
# A delete names chunks only through these tables; what they do not hold is never guessed.
_node_info: OrderedDict[str, tuple[str | None, str | None]] = OrderedDict()
_ref_chunks: OrderedDict[str, dict[str, None]] = OrderedDict()
_identity_lock = threading.Lock()
_Target = tuple[str | None, list[str]]  # (source_id or None, chunk ids)


def _drop_chunk(node_id: str, info: tuple[str | None, str | None]) -> None:
    """Remove a chunk (already out of `_node_info`) from its document; the lock is held."""
    ref = info[1]
    if ref is not None and ref in _ref_chunks:
        _ref_chunks[ref].pop(node_id, None)
        if not _ref_chunks[ref]:
            del _ref_chunks[ref]


def _remember_nodes(nodes: object) -> None:
    """Record the chunks (those with an embedding, as `ingest.upsert`) a write carries."""
    try:
        if not isinstance(nodes, Sequence):
            return
        with _identity_lock:
            for node in nodes:
                if not isinstance(node, BaseNode) or node.embedding is None:
                    continue
                ref = node.ref_doc_id or None
                sid = _source_id(node, _doc_meta(node, None), ref or "") or None
                old = _node_info.get(node.node_id)
                if old is not None and old[1] != ref:  # re-parented: no longer the old doc's
                    _drop_chunk(node.node_id, old)
                _node_info[node.node_id] = (sid, ref)
                _node_info.move_to_end(node.node_id)
                if ref is not None:
                    _ref_chunks.setdefault(ref, {})[node.node_id] = None
                    _ref_chunks.move_to_end(ref)
            while len(_node_info) > _IDENTITY_CAP:
                _drop_chunk(*_node_info.popitem(last=False))
    except Exception:
        _log.warning("ctxflow ingest: could not record a source identity", exc_info=True)


def _delete_arg(args: tuple[Any, ...], kwargs: Mapping[str, Any], index: int, name: str) -> object:
    return args[index] if len(args) > index else kwargs.get(name)


def _delete_targets(name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> list[_Target]:
    """The chunks a delete call names, one entry per source, from what the writes told.

    Only chunk ids are named: the wrappers never report a document-level delete. A call whose
    chunks are unknown, a filter-only delete, ids with filters and `clear` name nothing.
    """
    base = name.removeprefix("a")
    ids: list[str] = []
    with _identity_lock:
        if base == "delete":
            ref = _delete_arg(args, kwargs, 0, "ref_doc_id")
            ids = (
                [i for i in _ref_chunks.get(ref, ()) if i in _node_info]
                if isinstance(ref, str)
                else []
            )
        elif base == "delete_nodes" and _delete_arg(args, kwargs, 1, "filters") is None:
            wanted = _delete_arg(args, kwargs, 0, "node_ids")
            ids = [i for i in wanted if i in _node_info] if isinstance(wanted, Sequence) else []
        groups: dict[str | None, list[str]] = defaultdict(list)
        for node_id in ids:
            groups[_node_info[node_id][0]].append(node_id)
    return list(groups.items())


def _forget(targets: Sequence[_Target]) -> None:
    """Drop the chunks of a delete that succeeded: they are no longer in the index."""
    with _identity_lock:
        for _sid, chunk_ids in targets:
            for node_id in chunk_ids:
                if (info := _node_info.pop(node_id, None)) is not None:
                    _drop_chunk(node_id, info)


def _open_delete_spans(targets: Sequence[_Target]) -> list[Span]:
    """Start one `ingest.delete` span per source, with the chunk ids that leave the index.

    Never raises: a failure here must not stop the user's delete.
    """
    spans: list[Span] = []
    try:
        run = _current_run.get()
        context = trace.set_span_in_context(run.span) if run is not None else None
        for sid, chunk_ids in targets:
            attributes: dict[str, Any] = dict(ingest_operation(INGEST_DELETE_SPAN))
            if sid:
                attributes[SOURCE_ID] = sid
            span = ingest_tracer().start_span(
                INGEST_DELETE_SPAN, context=context, attributes=attributes
            )
            set_chunks(span, chunk_ids)
            spans.append(span)
    except Exception:
        _log.warning("ctxflow ingest: could not report a vector store delete", exc_info=True)
    return spans


def _partly_unknown(
    name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any], targets: Sequence[_Target]
) -> bool:
    """True if a `delete_nodes` asked for more ids than the targets name."""
    if name.removeprefix("a") != "delete_nodes":
        return False
    wanted = _delete_arg(args, kwargs, 0, "node_ids")
    return isinstance(wanted, Sequence) and len(set(wanted)) > sum(len(ids) for _, ids in targets)


def _plan_delete(name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> list[_Target]:
    """`_delete_targets`, never raising; warns once per kind of call when it names nothing."""
    try:
        targets = _delete_targets(name, args, kwargs)
        if not targets or _partly_unknown(name, args, kwargs, targets):
            warn_once(
                f"delete-unnamed-{name.removeprefix('a')}",
                "A vector store `%s` names chunks that this process did not write (or none), so no "
                "`ingest.delete` span is emitted for them (`clear`, filters, and ids or documents "
                "this process did not write are never named). Report them with "
                "`ctxflow_otel.ingest.delete_span`",
                name,
            )
        return targets
    except Exception:
        _log.warning("ctxflow ingest: could not plan a vector store delete", exc_info=True)
        return []


def _finish_delete(
    spans: Sequence[Span], targets: Sequence[_Target], error: BaseException | None
) -> None:
    _end_write_spans(spans, error)
    if error is None:
        _forget(targets)


async def _await_deleted(
    awaitable: Awaitable[Any], spans: Sequence[Span], targets: Sequence[_Target]
) -> Any:
    token = _in_delete.set(True)
    try:
        result = await awaitable
    except BaseException as exc:
        _finish_delete(spans, targets, exc)
        raise
    finally:
        _reset_in_delete(token)
    _finish_delete(spans, targets, None)
    return result


def _wrap_delete(method: Callable[..., Any], name: str) -> Callable[..., Any]:
    """Report `method` (a vector store delete) as `ingest.delete` spans, see the module docstring.

    A call made inside a reported delete adds no span. The span ends when the call does: when
    `method` returns or, if it returns an awaitable, when that is awaited.
    """
    if inspect.iscoroutinefunction(method):

        @functools.wraps(method)
        async def awrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            if _in_delete.get():
                return await method(self, *args, **kwargs)
            targets = _plan_delete(name, args, kwargs)
            return await _await_deleted(
                method(self, *args, **kwargs), _open_delete_spans(targets), targets
            )

        setattr(awrapper, _WRAPPED_ATTR, True)
        return awrapper

    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _in_delete.get():
            return method(self, *args, **kwargs)
        targets = _plan_delete(name, args, kwargs)
        spans = _open_delete_spans(targets)
        token = _in_delete.set(True)
        try:
            result = method(self, *args, **kwargs)
        except BaseException as exc:
            _finish_delete(spans, targets, exc)
            raise
        finally:
            _reset_in_delete(token)
        if inspect.isawaitable(result):
            return _await_deleted(result, spans, targets)
        _finish_delete(spans, targets, None)
        return result

    setattr(wrapper, _WRAPPED_ATTR, True)
    return wrapper


def _reset_in_delete(token: Token[bool]) -> None:
    try:
        _in_delete.reset(token)
    except ValueError:  # left in another context (cancelled task): just clear it
        _in_delete.set(False)


def _wrap_store_class(cls: type) -> None:
    """Wrap the write and delete methods that `cls` itself defines (inherited ones are wrapped
    where they are defined). Abstract methods and already wrapped ones are left alone."""
    for name in (*_WRITE_METHODS, *_DELETE_METHODS):
        method = cls.__dict__.get(name)
        if not callable(method) or getattr(method, "__isabstractmethod__", False):
            continue
        if getattr(method, _WRAPPED_ATTR, False):
            continue
        wrapped = _wrap_write(method) if name in _WRITE_METHODS else _wrap_delete(method, name)
        setattr(cls, name, wrapped)
        _wrapped_methods.append((cls, name, method))


def _all_subclasses(cls: type) -> Iterable[type]:
    subs: list[type] = cls.__subclasses__()
    for sub in subs:
        yield sub
        yield from _all_subclasses(sub)


_HOOK_NAME: Final = "__pydantic_init_subclass__"


def _install_store_wrappers() -> None:
    """Wrap the vector stores loaded now and, by pydantic's subclass hook, those loaded later."""
    if _store_hook:
        return
    for root in (BasePydanticVectorStore, VectorStore):
        for cls in _all_subclasses(root):
            _wrap_store_class(cls)
    saved = BasePydanticVectorStore.__dict__.get(_HOOK_NAME, _NOT_SET)
    _store_hook["saved"] = saved

    def hook(cls: Any, /, **kwargs: Any) -> None:
        # chain to the hook that was there before us, else to the parent class's
        if saved is _NOT_SET:
            getattr(super(BasePydanticVectorStore, cls), _HOOK_NAME)(**kwargs)
        else:
            getattr(saved, "__func__", saved)(cls, **kwargs)
        _wrap_store_class(cls)

    setattr(BasePydanticVectorStore, _HOOK_NAME, classmethod(hook))


def _uninstall_store_wrappers() -> None:
    if not _store_hook:
        return
    saved = _store_hook.pop("saved")
    if saved is _NOT_SET:
        delattr(BasePydanticVectorStore, _HOOK_NAME)
    else:
        setattr(BasePydanticVectorStore, _HOOK_NAME, saved)
    while _wrapped_methods:
        cls, name, original = _wrapped_methods.pop()
        setattr(cls, name, original)
    with _identity_lock:
        _node_info.clear()
        _ref_chunks.clear()


def install_handler(deterministic: bool) -> BaseSpanHandler[BaseSpan]:
    """Register the handler on the global LlamaIndex dispatcher and return it."""
    handler = _IngestHandler()
    handler._deterministic = deterministic
    get_dispatcher().add_span_handler(handler)
    _install_store_wrappers()
    return handler


def uninstall_handler(handler: BaseSpanHandler[BaseSpan]) -> None:
    """Remove a handler returned by `install_handler` (no-op if it is gone)."""
    handlers = get_dispatcher().span_handlers
    if handler in handlers:
        handlers.remove(handler)
    _uninstall_store_wrappers()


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

    Each document gets `ctxflow.source_id` (path relative to `root`, POSIX separators, extension
    kept) and `ctxflow.source_hash` (`source_hash` of the file bytes) in its metadata.
    The source version
    is not put on the document (it would change `Document.hash` and re-embed on upserts):
    set it with `source_version()` or `CTXFLOW_SOURCE_VERSION`. The document id is the relative
    path WITH its extension (one document per file) or `<path>#i` (several, e.g. PDF pages), so
    re-reads keep their ids and `a.md` and `a.txt` never share one.
    Hidden files are skipped. One `ingest.parse` span per file records the parsed text length
    (never the text). Extra keyword arguments go to the reader; a `file_metadata` callable among
    them is still called and merged (the ctxflow keys win).
    `ctxflow.source_modified_at` from `file_metadata` goes on the parse span, not on documents.
    """
    base = Path(root)
    user_metadata = reader_kwargs.pop("file_metadata", None)
    documents: list[Document] = []
    for file in _visible_files(base):
        relative = file.relative_to(base).as_posix()
        source_id = relative
        file_hash = source_hash(file.read_bytes())
        meta = {SOURCE_ID: source_id, SOURCE_HASH: file_hash}

        with ingest_span(INGEST_PARSE_SPAN, attributes={SOURCE_ID: source_id}) as span:
            # The user's callable is called here, not by the reader: the source time goes on the
            # span whatever the reader does with the metadata (drops it, returns nothing, raises).
            given = {**user_metadata(str(file))} if user_metadata else {}
            moment = declared_modified_at(given.pop(SOURCE_MODIFIED_AT, None))
            if moment:
                span.set_attribute(SOURCE_MODIFIED_AT, moment)

            merged = {**given, **meta}

            def file_metadata(_: str, metadata: dict[str, Any] = merged) -> dict[str, Any]:
                return dict(metadata)

            reader = SimpleDirectoryReader(
                input_files=[str(file)], file_metadata=file_metadata, **reader_kwargs
            )
            # a reader can open `ingest.parse` spans of its own (Docling): same time on them
            with source_modified_at(moment) if moment else nullcontext():
                loaded = reader.load_data()
            for i, document in enumerate(loaded):
                document.id_ = relative if len(loaded) == 1 else f"{relative}#{i}"
                document.excluded_embed_metadata_keys = [
                    *document.excluded_embed_metadata_keys,
                    *meta,
                ]
                document.excluded_llm_metadata_keys = [
                    *document.excluded_llm_metadata_keys,
                    *meta,
                ]
            set_parse_chars(span, sum(len(d.text) for d in loaded))
            # The read of the original: its version in force now, changed or not. The
            # unversioned label is the one `stamp_chunks` gives the pages of this file.
            label = unversioned_label([file_hash] * len(loaded))
            span.set_attributes(
                source_read_attributes(source_id, file_hash, current_source_version() or label)
            )
        documents.extend(loaded)
    return documents


def _finish_deferred_install() -> None:
    """Complete a handler install that fired while this module was still importing."""
    from ctxflow_otel.ingest import LlamaIndexIngestInstrumentor

    LlamaIndexIngestInstrumentor().finish_pending_install()


_finish_deferred_install()
