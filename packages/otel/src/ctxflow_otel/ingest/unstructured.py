"""Unstructured ingestion extra (`ctxflow-otel[unstructured]`, unstructured 0.27.x).

`init()` / `ctxflow-instrument` wrap the public functions of the library the moment it is imported
(wrapt post-import hooks; nothing is patched on disk). An app that imports a function BEFORE
`init()` (`from unstructured.partition.auto import partition`) keeps the unwrapped one: call
`init()` first.

Parse. `partition` and `partition_md/text/html/...` -> `ingest.parse` (source id, sha256 of the
ORIGINAL bytes, text length). Only the outermost call emits: `partition()` calling `partition_md`
is one span. Each returned element gets the C1 keys `ctxflow.source_id` and `ctxflow.source_hash`
in its metadata so a later, separate chunk step (the `unstructured-ingest` pipeline serializes
elements between steps) knows where its input came from.

Chunk. `chunk_by_title`, `chunk_elements` and `unstructured.chunking.dispatch.chunk` (what
`partition(chunking_strategy=...)` and the ingest pipeline call) -> `ingest.chunk`. C1 goes into
every chunk's `ElementMetadata` as namespaced ad-hoc keys (`ctxflow.source_id`,
`ctxflow.source_version`, `ctxflow.source_hash`, `ctxflow.chunker_version`, `ctxflow.id_mode`).
Unlike `orig_elements`' siblings, they survive `to_dict` / `elements_to_json` /
`elements_from_dicts`, and the ingest pipeline's ndjson files. The keys are NOT mapped to a
destination column: a destination whose table has a fixed schema (e.g. `postgres`) drops them
unless its schema has a JSON `metadata` column.

Identity (C1). `source_id`: the one the parse step recorded; else `file_directory/filename` of the
element relative to `CTXFLOW_SOURCE_ROOT` (extension kept); else its bare `filename` (the
directory is lost: set `CTXFLOW_SOURCE_ROOT`); else `h:<12 hex>` of the texts. Never an absolute
path. `source_version` (on the chunk only): `ctxflow.source_version` element metadata, else
`source_version()` / `CTXFLOW_SOURCE_VERSION`, else the connector's `data_source.version`, else
`h:<12 hex>` of the source hash (warned once). `source_hash`: the one the parse step recorded
(original bytes), else sha256 of the element texts. A chunk call that receives elements of several
sources is split per source (each chunked on its own), so no chunk mixes documents.

Ids (C2). Unstructured's own ids are not C2: `chunk_by_title` returns random uuid4 ids, and the
pipeline's re-hash (`assign_and_map_hash_ids`) is content-deterministic but built from the bare
filename (not the source path or version), so two `a/x.md` and `b/x.md` with the same text collide
and a new source version does not move them. So, with `CTXFLOW_DETERMINISTIC_IDS` on, chunk ids
become `uuid5(NS, source_id|source_version|chunker_version|<source_id>:<i>)` (`i` = position among
the chunks of that source), in both paths (for the pipeline the ids are redone after
`assign_and_map_hash_ids`, and `parent_id` is remapped). With it off, Unstructured's ids are left
untouched and `ctxflow.id_mode=default` is recorded. Chunker version:
`unstructured-<by_title|basic>-<10 hex>`, the hash of the chunker's call configuration (every
parameter with its default, `None` dropped).

Spans carry ids, hashes and lengths only, never element text.
"""

import contextvars
import inspect
import json
import logging
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import (
    INGEST_CHUNK_SPAN,
    INGEST_PARSE_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
    IdMode,
)
from unstructured.chunking import basic, title
from unstructured.documents.elements import Element

from ctxflow_otel.ingest.common import (
    ChunkSource,
    chunk_id,
    chunk_metadata,
    current_source_version,
    fallback_source_version,
    ingest_span,
    relative_source,
    set_chunks,
    set_parse_chars,
    sha256_hex,
    warn_once,
    warn_unversioned,
)

__all__ = [
    "CHUNK_TARGETS",
    "PARSE_TARGETS",
    "Identity",
    "chunker_version",
    "document_identity",
    "Stamped",
    "stamp_chunks",
    "make_chunk_wrapper",
    "pipeline_chunk_scope",
    "wrap_parse",
]

_log = logging.getLogger(__name__)

# Tested: auto, md, text, html. The rest use the same wrapper (best effort).
_PARTITIONERS: Final = (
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

# module -> public functions to wrap.
PARSE_TARGETS: Final[dict[str, tuple[str, ...]]] = {
    "unstructured.partition.auto": ("partition",),
    **{f"unstructured.partition.{m}": (f"partition_{m}",) for m in _PARTITIONERS},
}
CHUNK_TARGETS: Final[dict[str, tuple[str, ...]]] = {
    "unstructured.chunking.dispatch": ("chunk",),
    "unstructured.chunking.title": ("chunk_by_title",),
    "unstructured.chunking.basic": ("chunk_elements",),
}

_CHUNKERS: Final[dict[str, Callable[..., list[Element]]]] = {
    "by_title": title.chunk_by_title,
    "basic": basic.chunk_elements,
}


@dataclass(frozen=True, slots=True)
class Identity:
    """Where a parsed document came from: its C1 id and the sha256 of its original bytes."""

    source_id: str | None
    source_hash: str | None


_parsing: contextvars.ContextVar[Identity | None] = contextvars.ContextVar(
    "ctxflow_unstructured_parsing", default=None
)
_override: contextvars.ContextVar[Identity | None] = contextvars.ContextVar(
    "ctxflow_unstructured_identity", default=None
)
_in_pipeline_chunk: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ctxflow_unstructured_pipeline_chunk", default=False
)


@contextmanager
def document_identity(identity: Identity) -> Iterator[None]:
    """Label the documents parsed inside the block with `identity` (the pipeline uses it)."""
    token = _override.set(identity)
    try:
        yield
    finally:
        _override.reset(token)


# --- Parse ----------------------------------------------------------------------------------------


def _source_from_path(path: str | Path) -> str:
    """C1 `source_id` of a local file: relative to `CTXFLOW_SOURCE_ROOT`, else its bare name."""
    relative = relative_source(path)
    if relative is not None:
        return relative
    warn_once(
        "unstructured-no-root",
        "CTXFLOW_SOURCE_ROOT is not set (or does not contain %s): the source id is the bare file "
        "name, so files with the same name in different folders share a source",
        Path(path).name,
    )
    return Path(path).name


def _parse_identity(args: Sequence[Any], kwargs: Mapping[str, Any]) -> Identity:
    """Identity of the document a `partition*` call receives (`filename`, `file` or `text`)."""
    if (override := _override.get()) is not None:
        return override
    filename = args[0] if args else kwargs.get("filename")
    file = args[1] if len(args) > 1 else kwargs.get("file")
    text = kwargs.get("text")
    try:
        if isinstance(filename, str | Path):
            path = Path(filename)
            return Identity(_source_from_path(path), sha256_hex(path.read_bytes()))
        if file is not None and hasattr(file, "read") and hasattr(file, "seek"):
            position = file.tell()
            raw = file.read()
            file.seek(position)
            name = getattr(file, "name", None)
            return Identity(
                _source_from_path(name) if isinstance(name, str) else None, sha256_hex(raw)
            )
        if isinstance(text, str):
            return Identity(None, sha256_hex(text))
    except (OSError, ValueError):
        pass
    return Identity(None, None)


def _record(element: Element, key: str, value: str) -> None:
    setattr(element.metadata, key, value)


def wrap_parse(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
    """wrapt wrapper of `partition` / `partition_*`: one `ingest.parse` span, C1 origin keys."""
    if _parsing.get() is not None:
        return wrapped(*args, **kwargs)
    identity = _parse_identity(args, kwargs)
    token = _parsing.set(identity)
    attributes: dict[str, Any] = {}
    if identity.source_id:
        attributes[SOURCE_ID] = identity.source_id
    if identity.source_hash:
        attributes[SOURCE_HASH] = identity.source_hash
    try:
        with ingest_span(INGEST_PARSE_SPAN, attributes=attributes) as span:
            elements: list[Element] = wrapped(*args, **kwargs)
            for element in elements:
                origin = {SOURCE_ID: identity.source_id, SOURCE_HASH: identity.source_hash}
                for key, value in origin.items():
                    if value and getattr(element.metadata, key, None) is None:
                        _record(element, key, value)
            set_parse_chars(span, sum(len(e.text) for e in elements))
            return elements
    finally:
        _parsing.reset(token)


# --- Chunk ----------------------------------------------------------------------------------------


def chunker_version(
    kind: str, chunker: Callable[..., Any] | None, kwargs: Mapping[str, Any]
) -> str:
    """`unstructured-<kind>-<10 hex>`: the chunker plus a hash of its full call configuration.

    Every parameter of `chunker` counts with its default applied; `None` (= library default) is
    dropped; `elements` and parameters the chunker does not take are ignored. Same configuration,
    same version, in any process.
    """
    config: dict[str, Any] = {}
    if chunker is not None:
        bound = inspect.signature(chunker).bind_partial(**kwargs)
        bound.apply_defaults()
        for name, value in sorted(bound.arguments.items()):
            if name != "elements" and value is not None:
                config[name] = value
    digest = sha256_hex(json.dumps(config, sort_keys=True, default=str, separators=(",", ":")))
    return f"unstructured-{kind}-{digest[:10]}"


def _element_source(element: Element, parsing: Identity | None) -> str | None:
    """C1 `source_id` of one input element (see the module docstring for the precedence)."""
    if value := getattr(element.metadata, SOURCE_ID, None):
        return str(value)
    if parsing is not None and parsing.source_id:
        return parsing.source_id
    name = element.metadata.filename
    if not name:
        return None
    directory = element.metadata.file_directory
    if directory and (relative := relative_source(str(Path(directory) / name))):
        return relative
    return _source_from_path(name)


def _split_by_source(
    elements: Sequence[Element], parsing: Identity | None
) -> list[tuple[str | None, list[Element]]]:
    """Group input elements by source, keeping order (`None` = no known source)."""
    groups: dict[str | None, list[Element]] = {}
    for element in elements:
        groups.setdefault(_element_source(element, parsing), []).append(element)
    return list(groups.items())


def _version_for(inputs: Sequence[Element], source_id: str, source_hash: str) -> str:
    for element in inputs:
        if value := getattr(element.metadata, SOURCE_VERSION, None):
            return str(value)
    explicit = current_source_version()
    if explicit:
        return explicit
    for element in inputs:
        data_source = element.metadata.data_source
        if data_source is not None and data_source.version:
            return str(data_source.version)
    warn_unversioned(source_id)
    return fallback_source_version(source_hash)


@dataclass(frozen=True, slots=True)
class Stamped:
    """What `stamp_chunks` did for one source."""

    source: ChunkSource
    chunker_version: str
    ids: list[str] = field(default_factory=list)


def stamp_chunks(
    inputs: Sequence[Element],
    chunks: Sequence[Element],
    kind: str,
    chunker: Callable[..., Any] | None,
    kwargs: Mapping[str, Any],
    source_id: str | None,
    deterministic: bool,
) -> Stamped:
    """Write C1 (and, if `deterministic`, C2 ids) into the chunks of ONE source, in place."""
    parsing = _parsing.get()
    texts = sha256_hex("\n".join(e.text for e in inputs))
    if source_id is None:
        source_id = f"h:{texts[:12]}"
        warn_once("unstructured-no-source", "Chunks without a filename: source id is %s", source_id)
    source_hash = next(
        (str(h) for e in inputs if (h := getattr(e.metadata, SOURCE_HASH, None))),
        parsing.source_hash if parsing and parsing.source_hash else texts,
    )
    version = _version_for(inputs, source_id, source_hash)
    source = ChunkSource(source_id, version, source_hash)
    chunker_ver = chunker_version(kind, chunker, kwargs)
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    meta = chunk_metadata(source, chunker_ver, id_mode=mode)
    renamed: dict[str, str] = {}
    for i, chunk in enumerate(chunks):
        for key, value in meta.items():
            setattr(chunk.metadata, key, value)
        if deterministic:
            new_id = chunk_id(source_id, version, chunker_ver, f"{source_id}:{i}")
            renamed[chunk.id] = new_id
            chunk._element_id = new_id  # `Element.id` has no setter; this is what it returns
    if renamed:
        for chunk in chunks:
            if chunk.metadata.parent_id in renamed:
                chunk.metadata.parent_id = renamed[chunk.metadata.parent_id]
    return Stamped(source, chunker_ver, [c.id for c in chunks])


def _emit_chunk_spans(stamped: Iterable[Stamped], deterministic: bool, start_ns: int) -> None:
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


def _chunk_call(
    wrapped: Callable[..., Any], args: Sequence[Any], kwargs: Mapping[str, Any]
) -> tuple[list[Element], str, Callable[..., Any] | None, dict[str, Any]]:
    """Resolve `(strategy kind, chunker, chunker kwargs)` from a chunk call's arguments."""
    name = getattr(wrapped, "__name__", "")
    if name == "chunk":  # dispatch.chunk(elements, chunking_strategy, **kwargs)
        bound = inspect.signature(wrapped).bind(*args, **kwargs)
        elements = list(bound.arguments["elements"])
        kind = str(bound.arguments["chunking_strategy"])
        chunker = _CHUNKERS.get(kind)
        omnibus = bound.arguments.get("kwargs", {})
        accepted = set(inspect.signature(chunker).parameters) if chunker else set()
        return elements, kind, chunker, {k: v for k, v in omnibus.items() if k in accepted}
    kind = "by_title" if name == "chunk_by_title" else "basic"
    bound = inspect.signature(wrapped).bind(*args, **kwargs)
    elements = list(bound.arguments["elements"])
    return elements, kind, wrapped, dict(bound.arguments)


def make_chunk_wrapper(deterministic: bool) -> Callable[..., Any]:
    """The wrapt wrapper for `chunk_by_title`, `chunk_elements` and `dispatch.chunk`."""

    def wrapper(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        return wrap_chunk(wrapped, args, kwargs, deterministic)

    return wrapper


def wrap_chunk(
    wrapped: Callable[..., Any], args: Sequence[Any], kwargs: Mapping[str, Any], deterministic: bool
) -> list[Element]:
    """Chunk per source, stamp C1/C2 and emit one `ingest.chunk` span per source."""
    elements, kind, chunker, config = _chunk_call(wrapped, args, kwargs)
    inputs = [e for e in elements if isinstance(e, Element)]
    if len(inputs) != len(elements) or not inputs:
        return list(wrapped(*args, **kwargs))
    start = time.time_ns()
    groups = _split_by_source(inputs, _parsing.get())
    stamped: list[Stamped] = []
    out: list[Element] = []
    for source_id, group in groups:
        if len(groups) == 1:
            chunks = list(wrapped(*args, **kwargs))
        else:
            chunks = _rechunk(wrapped, args, kwargs, group)
        stamped.append(stamp_chunks(group, chunks, kind, chunker, config, source_id, deterministic))
        out.extend(chunks)
    if not _in_pipeline_chunk.get():
        _emit_chunk_spans(stamped, deterministic, start)
    return out


def _rechunk(
    wrapped: Callable[..., Any],
    args: Sequence[Any],
    kwargs: Mapping[str, Any],
    group: list[Element],
) -> list[Element]:
    """Call the chunker again with `group` instead of the original `elements` argument."""
    if "elements" in kwargs:
        return list(wrapped(**{**kwargs, "elements": group}))
    return list(wrapped(group, *args[1:], **kwargs))


def pipeline_chunk_scope() -> contextvars.ContextVar[bool]:
    """Flag set by the pipeline wrapper: it emits the spans itself, after re-hashing the ids."""
    return _in_pipeline_chunk
