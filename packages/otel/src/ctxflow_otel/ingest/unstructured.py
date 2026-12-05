"""Unstructured ingestion extra (`ctxflow-otel[unstructured]`, unstructured 0.27.x).

`init()` / `ctxflow-instrument` wrap the public functions of the library the moment it is imported
(wrapt post-import hooks; nothing is imported by `init()` itself). An app that imports a function
BEFORE `init()` (`from unstructured.partition.auto import partition`) keeps the unwrapped one:
call `init()` first.

Parse. `partition` and `partition_md/text/html/...` -> `ingest.parse` (source id, source hash of the
ORIGINAL bytes, text length). Only the outermost call emits: `partition()` calling `partition_md`
is one span. Each returned element gets the C1 keys `ctxflow.source_id` and `ctxflow.source_hash`
in its metadata so a later, separate chunk step (the `unstructured-ingest` pipeline serializes
elements between steps) knows where its input came from.

Chunk. `chunk_by_title`, `chunk_elements` and `unstructured.chunking.dispatch.chunk` (what
`partition(chunking_strategy=...)` and the ingest pipeline call) -> `ingest.chunk`; one span per
chunk call and source, however the chunker is reached. C1 goes into every chunk's `ElementMetadata`
as namespaced ad-hoc keys (`ctxflow.source_id`, `ctxflow.source_version`, `ctxflow.source_hash`,
`ctxflow.chunker_version`, `ctxflow.id_mode`, and `ctxflow.source_title` when an input element
has one). They survive `to_dict` / `elements_to_json` /
`elements_from_dicts` and the pipeline's ndjson files. They are NOT mapped to a destination
column: see the README for flattened destinations.

Identity (C1). `source_id`: the one the parse step recorded; else `file_directory/filename` of the
element relative to `CTXFLOW_SOURCE_ROOT` (extension kept); else its bare `filename` (the
directory is lost: set `CTXFLOW_SOURCE_ROOT`); else `h:<12 hex>` of the texts. Never an absolute
path. `source_version` (on the chunk only): `ctxflow.source_version` element metadata, else
`source_version()` / `CTXFLOW_SOURCE_VERSION`, else the connector's `data_source.version`, else
`h:<12 hex>` of the source hash. `source_title` (optional): the `ctxflow.source_title` of the
first input element that has a valid one (1 to 256 characters of text); it is not part of any id
or hash. `source_hash`: the one the parse step recorded (original
bytes), else the sha256 of the element texts. A chunk call that receives elements of several
sources is split per source (each chunked on its own, so no chunk mixes documents; this changes
the output even with ids off).

Ids (C2). Unstructured's own ids are not C2: `chunk_by_title` returns random uuid4 ids, and the
library re-hashes them afterwards from the bare filename, text and position (so `a/x.md` and
`b/x.md` with the same text collide and a new source version does not move them). With
`CTXFLOW_DETERMINISTIC_IDS` on:

    chunk_id = uuid5(NS, f"{source_id}|{source_version}|{chunker_version}|{base}:{i}")

`i` is the position of the chunk among the chunks of ONE chunk call and source. `base` is the id of
the first input element of that call if it is content-derived (partition ids hash filename, text,
page and position; the ingest pipeline's chunk step receives them), else (a random uuid4 id: hand
built elements, or `partition(chunking_strategy=...)`, which chunks before the library hashes)
`h:<16 hex of the sha256 of the input texts>`. So a source chunked in several calls gets distinct
ids, and re-running the same inputs gives the same ids. The ids are applied again after the
library's own re-hash (`partition(chunking_strategy=...)`, the pipeline's chunk step) and
`parent_id` is remapped. With the flag off, the library's ids stay and `id_mode=default` is
recorded. `chunker_version` is `unstructured-<by_title|basic>-<10 hex>`: the hash of the chunker's
EFFECTIVE options (the library's own defaults resolved), so the direct call and the pipeline give
the same version for the same effective configuration.

Spans carry ids, hashes and lengths only, never element text.
"""

import contextvars
import importlib
import inspect
import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import (
    INGEST_CHUNK_SPAN,
    INGEST_PARSE_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_TITLE,
    SOURCE_VERSION,
    IdMode,
)
from unstructured.documents.elements import Element

from ctxflow_otel.ingest.common import (
    CHUNK_OWNED_KEYS,
    ChunkSource,
    chunk_id,
    chunk_metadata,
    chunk_text_hashes,
    current_source_version,
    declared_title,
    fallback_source_version,
    ingest_span,
    is_random_id,
    nonempty,
    open_parse_span,
    relative_source,
    set_chunks,
    set_parse_chars,
    sha256_file,
    sha256_hex,
    source_hash,
    source_read_attributes,
    unversioned_label,
    warn_once,
    warn_unversioned,
)

__all__ = [
    "Identity",
    "Stamped",
    "chunk_scope",
    "chunker_version",
    "document_identity",
    "emit_chunk_spans",
    "finish_chunk_scope",
    "make_chunk_wrapper",
    "wrap_parse",
]

_log = logging.getLogger(__name__)

_CHUNKER_FUNCTIONS: Final = {
    "by_title": ("unstructured.chunking.title", "chunk_by_title"),
    "basic": ("unstructured.chunking.basic", "chunk_elements"),
}
# Effective options that shape the chunks (resolved by the library's own options classes).
_OPTION_NAMES: Final = (
    "hard_max",
    "soft_max",
    "combine_text_under_n_chars",
    "multipage_sections",
    "overlap",
    "overlap_all",
    "include_orig_elements",
    "repeat_table_headers",
    "skip_table_chunking",
    "isolate_table",
)


@dataclass(frozen=True, slots=True)
class Identity:
    """Where a parsed document came from: its C1 id and the sha256 of its original bytes."""

    source_id: str | None
    source_hash: str | None


@dataclass(frozen=True, slots=True)
class Stamped:
    """What `stamp_chunks` did for one source of one chunk call."""

    source: ChunkSource
    chunker_version: str
    ids: list[str] = field(default_factory=list)
    hashes: list[str] = field(default_factory=list)  # text hash of each chunk, same order as ids


@dataclass(slots=True)
class ChunkScope:
    """Collects the chunk calls made inside a parse or a pipeline chunk step.

    The library re-hashes ids after the chunker returns: the owner of the scope re-applies
    `c2_ids` (deterministic mode) to what it finally returns and emits the spans then.
    """

    start_ns: int = field(default_factory=time.time_ns)
    groups: list[Stamped] = field(default_factory=list)
    c2_ids: list[str] = field(default_factory=list)
    deterministic: bool = False


_parsing: contextvars.ContextVar[Identity | None] = contextvars.ContextVar(
    "ctxflow_unstructured_parsing", default=None
)
_override: contextvars.ContextVar[Identity | None] = contextvars.ContextVar(
    "ctxflow_unstructured_identity", default=None
)
_scope: contextvars.ContextVar[ChunkScope | None] = contextvars.ContextVar(
    "ctxflow_unstructured_scope", default=None
)
_chunking: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ctxflow_unstructured_chunking", default=False
)


@contextmanager
def document_identity(identity: Identity) -> Iterator[None]:
    """Label the documents parsed inside the block with `identity` (the pipeline uses it)."""
    token = _override.set(identity)
    try:
        yield
    finally:
        _override.reset(token)


@contextmanager
def chunk_scope() -> Iterator[ChunkScope]:
    """Open a scope that defers the `ingest.chunk` spans and C2 ids to its owner."""
    scope = ChunkScope()
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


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


def _named_source(name: str | Path) -> str:
    """`source_id` for a caller-given name (`metadata_filename`): a relative one is kept as is."""
    if not Path(name).is_absolute():
        return Path(name).as_posix()
    return _source_from_path(name)


def _parse_identity(
    wrapped: Callable[..., Any], args: Sequence[Any], kwargs: Mapping[str, Any]
) -> Identity:
    """Identity of the document a `partition*` call receives (`filename`, `file` or `text`)."""
    if (override := _override.get()) is not None:
        return override
    try:
        given = inspect.signature(wrapped).bind_partial(*args, **kwargs).arguments
    except TypeError:  # the call is invalid: the library will raise it
        return Identity(None, None)
    filename = given.get("filename")
    file = given.get("file")
    text = given.get("text")
    named = given.get("metadata_filename")
    try:
        if isinstance(filename, str | Path):
            path = Path(filename)
            source = _named_source(named) if named else _source_from_path(path)
            return Identity(source, sha256_file(path))
        if file is not None and hasattr(file, "read") and hasattr(file, "seek"):
            position = file.tell()
            raw = file.read()
            file.seek(position)
            name = named or getattr(file, "name", None)
            return Identity(
                _named_source(name) if isinstance(name, str | Path) else None, source_hash(raw)
            )
        if isinstance(text, str):
            return Identity(_named_source(named) if named else None, source_hash(text))
    except (OSError, ValueError):
        pass
    return Identity(None, None)


def wrap_parse(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
    """wrapt wrapper of `partition` / `partition_*`: one `ingest.parse` span, C1 origin keys."""
    if _parsing.get() is not None:
        return wrapped(*args, **kwargs)
    identity = _parse_identity(wrapped, args, kwargs)
    token = _parsing.set(identity)
    attributes: dict[str, Any] = {}
    if identity.source_id:
        attributes[SOURCE_ID] = identity.source_id
    if identity.source_hash:
        attributes[SOURCE_HASH] = identity.source_hash
    # One parse, one span: inside an `ingest.parse` someone else opened (the app's own, or another
    # extra's) this call joins it and does not write its attributes.
    joined = open_parse_span() is not None
    try:
        with (
            nullcontext() if joined else ingest_span(INGEST_PARSE_SPAN, attributes=attributes)
        ) as span:
            outer = _scope.get()
            with nullcontext(outer) if outer is not None else chunk_scope() as scope:
                elements: list[Element] = wrapped(*args, **kwargs)
            origin = {SOURCE_ID: identity.source_id, SOURCE_HASH: identity.source_hash}
            for element in elements:
                for key, value in origin.items():
                    if value and getattr(element.metadata, key, None) is None:
                        setattr(element.metadata, key, value)
            if span is not None:
                set_parse_chars(span, sum(len(e.text) for e in elements))
            if span is not None and identity.source_id:
                # The version in force now, by the same rule `stamp_chunks` uses for its chunks.
                found_hash = identity.source_hash or ""
                version = _version_for(elements, identity.source_id, found_hash)
                span.set_attributes(source_read_attributes(identity.source_id, found_hash, version))
            if scope is not outer and scope.groups:
                finish_chunk_scope(scope, [e.id for e in elements], _rename_elements(elements))
            return elements
    finally:
        _parsing.reset(token)


# --- Chunk ----------------------------------------------------------------------------------------


def _chunker_function(kind: str) -> Callable[..., Any] | None:
    """The library's own (unwrapped) chunk function for `kind`, or None for unknown strategies."""
    target = _CHUNKER_FUNCTIONS.get(kind)
    if target is None:
        return None
    function = getattr(importlib.import_module(target[0]), target[1])
    return getattr(function, "__wrapped__", function)  # type: ignore[no-any-return]


def _effective_options(kind: str, requested: Mapping[str, Any]) -> dict[str, Any]:
    """The options the library will really use, defaults resolved by its own options classes."""
    if kind == "by_title":
        options_cls = importlib.import_module("unstructured.chunking.title")._ByTitleChunkingOptions
    else:
        options_cls = importlib.import_module("unstructured.chunking.base").ChunkingOptions
    options = options_cls.new(**{k: v for k, v in requested.items() if v is not None})
    resolved: dict[str, Any] = {}
    for name in _OPTION_NAMES:
        try:
            resolved[name] = getattr(options, name)
        except (AttributeError, ValueError):
            continue
    return resolved


def chunker_version(kind: str, requested: Mapping[str, Any]) -> str:
    """`unstructured-<kind>-<10 hex>`: the chunker plus a hash of its effective options.

    `requested` are the chunker's keyword arguments as given (`None` = library default). The
    options count after the library resolved its defaults, so `max_characters=500`, `None` and
    the pipeline's own defaults give one version. Falls back to the requested non-`None` values
    if the options classes of the library change.
    """
    try:
        config = _effective_options(kind, requested)
    except Exception:  # noqa: BLE001 - library internals changed or the options are invalid
        config = {k: v for k, v in sorted(requested.items()) if v is not None}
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
        if value := nonempty(getattr(element.metadata, SOURCE_VERSION, None)):
            return value
    explicit = current_source_version()
    if explicit:
        return explicit
    for element in inputs:
        data_source = element.metadata.data_source
        if data_source is not None and data_source.version:
            return str(data_source.version)
    warn_unversioned(source_id)
    return unversioned_label([source_hash])


def _ordinal_base(inputs: Sequence[Element]) -> str:
    """C2 `base` of a chunk call: `h:<16 hex>` of the id of the first element if content-derived,
    else of the input texts."""
    first = inputs[0]
    derived = not is_random_id(str(first.id))
    return (
        f"h:{source_hash(str(first.id) if derived else chr(0).join(e.text for e in inputs))[:16]}"
    )


def stamp_chunks(
    inputs: Sequence[Element],
    chunks: Sequence[Element],
    kind: str,
    requested: Mapping[str, Any],
    source_id: str | None,
    deterministic: bool,
) -> Stamped:
    """Write C1 (and, if `deterministic`, C2 ids) into the chunks of ONE source, in place."""
    parsing = _parsing.get()
    fallback_hash = source_hash("\n".join(e.text for e in inputs))
    if source_id is None:
        source_id = fallback_source_version(fallback_hash)
        warn_once(
            "unstructured-no-source",
            "Chunks without a filename: source id is %s (a hash of the texts, so it changes with "
            "the content; pass a filename)",
            source_id,
        )
    document_hash = next(
        (h for e in inputs if (h := nonempty(getattr(e.metadata, SOURCE_HASH, None)))),
        parsing.source_hash if parsing and parsing.source_hash else fallback_hash,
    )
    version = _version_for(inputs, source_id, document_hash)
    title = declared_title(*(getattr(e.metadata, SOURCE_TITLE, None) for e in inputs))
    source = ChunkSource(source_id, version, document_hash, title)
    chunker_ver = chunker_version(kind, requested)
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    meta = chunk_metadata(source, chunker_ver, id_mode=mode)
    base = _ordinal_base(inputs) if deterministic else ""
    renamed: dict[str, str] = {}
    for i, chunk in enumerate(chunks):
        for key in CHUNK_OWNED_KEYS:
            if key not in meta and getattr(chunk.metadata, key, None) is not None:
                setattr(chunk.metadata, key, None)  # inherited: never left on the chunk
        for key, value in meta.items():
            setattr(chunk.metadata, key, value)
        if deterministic:
            new_id = chunk_id(source_id, version, chunker_ver, f"{base}:{i}")
            renamed[chunk.id] = new_id
            chunk._element_id = new_id  # `Element.id` has no setter; this is what it returns
    if renamed:
        for chunk in chunks:
            if chunk.metadata.parent_id in renamed:
                chunk.metadata.parent_id = renamed[chunk.metadata.parent_id]
    return Stamped(
        source, chunker_ver, [c.id for c in chunks], chunk_text_hashes(c.text for c in chunks)
    )


def emit_chunk_spans(stamped: Sequence[Stamped], deterministic: bool, start_ns: int) -> None:
    """One `ingest.chunk` span per source of a chunk call."""
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT
    for item in stamped:
        with ingest_span(
            INGEST_CHUNK_SPAN,
            item.source,
            chunker_version=item.chunker_version,
            id_mode=mode,
            start_time=start_ns,
        ) as span:
            set_chunks(span, item.ids, item.hashes)


def finish_chunk_scope(
    scope: ChunkScope, current_ids: list[str], rename: Callable[[Sequence[str]], None]
) -> None:
    """Re-apply C2 ids on what the library finally returned, then emit the deferred spans.

    `current_ids` are the ids of the final output, in chunk order; `rename` gives it the
    new ids, in the same order (ids and `parent_id`). Does nothing if the library added or dropped
    elements (ids and spans would be guesses).
    """
    if len(current_ids) != len(scope.c2_ids):
        return
    ids = current_ids
    if scope.deterministic:
        rename(scope.c2_ids)
        ids = scope.c2_ids
    offset = 0
    final: list[Stamped] = []
    for group in scope.groups:
        final.append(replace(group, ids=ids[offset : offset + len(group.ids)]))
        offset += len(group.ids)
    emit_chunk_spans(final, scope.deterministic, scope.start_ns)


def _rename_elements(elements: Sequence[Element]) -> Callable[[Sequence[str]], None]:
    def rename(new_ids: Sequence[str]) -> None:
        mapping = {e.id: new for e, new in zip(elements, new_ids, strict=True)}
        for element, new_id in zip(elements, new_ids, strict=True):
            element._element_id = new_id
            if element.metadata.parent_id in mapping:
                element.metadata.parent_id = mapping[element.metadata.parent_id]

    return rename


def _call(
    wrapped: Callable[..., Any], args: Sequence[Any], kwargs: Mapping[str, Any], elements: Any
) -> list[Element]:
    """Call the chunker with `elements` in place of its original `elements` argument."""
    token = _chunking.set(True)
    try:
        if "elements" in kwargs:
            return list(wrapped(*args, **{**kwargs, "elements": elements}))
        return list(wrapped(elements, *args[1:], **kwargs))
    finally:
        _chunking.reset(token)


def _chunk_request(
    wrapped: Callable[..., Any], args: Sequence[Any], kwargs: Mapping[str, Any]
) -> tuple[list[Any], str, dict[str, Any]]:
    """`(elements, strategy kind, chunker kwargs)` of a chunk call, whichever function it is."""
    bound = inspect.signature(wrapped).bind(*args, **kwargs)
    elements = list(bound.arguments["elements"])  # a generator is consumed once: materialize
    if getattr(wrapped, "__name__", "") == "chunk":  # dispatch.chunk(elements, strategy, **kw)
        kind = str(bound.arguments["chunking_strategy"])
        function = _chunker_function(kind)
        accepted = set(inspect.signature(function).parameters) if function else set()
        omnibus = bound.arguments.get("kwargs", {})
        return elements, kind, {k: v for k, v in omnibus.items() if k in accepted}
    kind = "by_title" if wrapped.__name__ == "chunk_by_title" else "basic"
    return elements, kind, {k: v for k, v in bound.arguments.items() if k != "elements"}


def make_chunk_wrapper(deterministic: bool) -> Callable[..., Any]:
    """The wrapt wrapper for `chunk_by_title`, `chunk_elements` and `dispatch.chunk`."""

    def wrapper(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        if _chunking.get():  # `dispatch.chunk` reached a wrapped chunker: already counted
            return wrapped(*args, **kwargs)
        elements, kind, requested = _chunk_request(wrapped, args, kwargs)
        inputs = [e for e in elements if isinstance(e, Element)]
        if len(inputs) != len(elements) or not inputs:
            return _call(wrapped, args, kwargs, elements)
        start = time.time_ns()
        groups = _split_by_source(inputs, _parsing.get())
        stamped: list[Stamped] = []
        out: list[Element] = []
        for source_id, group in groups:
            chunks = _call(wrapped, args, kwargs, group if len(groups) > 1 else elements)
            stamped.append(stamp_chunks(group, chunks, kind, requested, source_id, deterministic))
            out.extend(chunks)
        if (scope := _scope.get()) is not None:
            scope.groups.extend(stamped)
            scope.c2_ids.extend(e.id for e in out)
            scope.deterministic = deterministic
        else:
            emit_chunk_spans(stamped, deterministic, start)
        return out

    return wrapper
