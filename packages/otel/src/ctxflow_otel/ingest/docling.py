"""Docling ingestion extra (`ctxflow-otel[docling]`, docling 2.x).

Two public entry points are wrapped (wrapt, post-import hooks, so nothing loads Docling in an app
that never converts):

- `DocumentConverter.convert_all` (`convert` calls it, so one hook covers both). Every converted
  document gets an `ingest.parse` span: `ctxflow.source_id` (path relative to
  `CTXFLOW_SOURCE_ROOT`, extension kept; outside the root `h:<12 hex>` of the file hash, with a
  one-time warning), `ctxflow.source_hash` (`source_hash` of the ORIGINAL file bytes, not of the
  text: plain sha256) and
  `ctxflow.parse.chars` (characters of the text items of the Docling document; size only). A failed
  conversion marks the span as an error, a skipped one gets `ctxflow.ingest.skipped`. Sources that
  are not a local file or a `DocumentStream` over bytes (URLs) get the span without identity.
- `DoclingReader.lazy_load_data` of `llama-index-readers-docling`, if installed. Each Document
  gets `ctxflow.source_id` and `ctxflow.source_hash` in its metadata (hidden from embeddings and
  LLMs; metadata the caller passed in `extra_info` wins; `ctxflow.source_modified_at` there goes
  on the `ingest.parse` span and is not kept in the metadata) and, if its id is a random uuid4, the
  source id as its id (only when it is a root-relative path). The LlamaIndex extra then takes C1
  from the Document, so the chunks of `DoclingNodeParser` carry the hash of the original file, not
  of the JSON the reader produced, and have stable ids for deterministic mode.

`DoclingNodeParser` chunks are stamped by the LlamaIndex extra; its chunker version is
`llamaindex-docling-<chunker kind>-<hash>` (the hash covers the chunker's fields: `max_tokens`,
tokenizer model, `merge_peers`...). Not covered: Docling used without LlamaIndex (no chunk
stamping; use `source_metadata()` to get C1 for your own chunks), `convert_string`, and ZIP
archives (members and everything after them in that call get no identity). `ingest.embed` of a
`DoclingNodeParser` run has no `ctxflow.chunks.ids` (the embedding call receives texts, not nodes).
"""

import logging
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import (
    INGEST_PARSE_SPAN,
    INGEST_SKIPPED,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_MODIFIED_AT,
    SOURCE_TITLE,
)
from opentelemetry.instrumentation.utils import unwrap
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue
from wrapt import wrap_function_wrapper

from ctxflow_otel.ingest.common import (
    declared_modified_at,
    declared_title,
    fallback_source_version,
    ingest_span,
    is_random_id,
    relative_source,
    set_parse_chars,
    sha256_file,
    source_hash,
    source_modified_at,
    source_read_attributes,
    warn_once,
)

__all__ = ["install_converter", "install_reader", "source_metadata", "uninstall"]

_log = logging.getLogger(__name__)
_CONVERTER: Final = "docling.document_converter"
_READER: Final = "llama_index.readers.docling.base"
_CACHE_MAX: Final = 512
_lock = threading.Lock()
_installed: set[str] = set()
_cache: dict[tuple[str, int, int], "_Identity"] = {}


@dataclass(frozen=True, slots=True)
class _Identity:
    """C1 of one original and the instant (ns) its hash was ready."""

    source_id: str
    source_hash: str
    stable: bool  # source_id is a path relative to CTXFLOW_SOURCE_ROOT (not a hash fallback)
    ready_ns: int

    def attributes(self) -> dict[str, AttributeValue]:
        return source_read_attributes(self.source_id, self.source_hash)


def _make(source_hash: str, relative: str | None, source_id_hint: str) -> _Identity:
    """`source_id` is the root-relative path, else `h:<12 hex>` of the file hash."""
    if relative is None:
        warn_once(
            "docling-source-id",
            "%s is not under CTXFLOW_SOURCE_ROOT: its source_id is a content hash "
            "`h:<hash>` (it changes with the content). Set CTXFLOW_SOURCE_ROOT to get path "
            "source ids",
            source_id_hint,
        )
    return _Identity(
        relative or fallback_source_version(source_hash),
        source_hash,
        relative is not None,
        time.time_ns(),
    )


def _identity(source: object) -> _Identity | None:
    """C1 of the original: a local file or an in-memory stream (None: a URL, or not readable)."""
    if isinstance(source, str | Path):
        path = Path(source)
        try:
            stat = path.stat()
        except OSError:
            return None  # a URL, or a path that does not exist (Docling will raise)
        if not path.is_file():
            return None
        key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        with _lock:
            cached = _cache.get(key)
        if cached is not None:
            return cached
        found = _make(sha256_file(path), relative_source(path), path.name)
        with _lock:
            if len(_cache) >= _CACHE_MAX:
                _cache.clear()
            _cache[key] = found
        return found
    name = getattr(source, "name", None)
    buffer = getattr(getattr(source, "stream", None), "getbuffer", None)  # BytesIO
    if isinstance(name, str) and callable(buffer):
        return _make(source_hash(bytes(buffer())), None, name)
    return None


def source_metadata(source: str | Path, *, title: str | None = None) -> dict[str, str]:
    """C1 metadata (`ctxflow.source_id`, `ctxflow.source_hash`) of a local file, else `{}`.

    For code that chunks Docling output itself: put it in the metadata of your chunks. The
    source id is the path relative to `CTXFLOW_SOURCE_ROOT`, else `h:<12 hex>` of the file hash.
    `title` (optional, 1 to 256 characters) adds `ctxflow.source_title`; an invalid one is ignored.
    """
    found = _identity(source)
    if found is None:
        return {}
    return {
        SOURCE_ID: found.source_id,
        **({SOURCE_HASH: found.source_hash} if found.source_hash else {}),
        **({SOURCE_TITLE: valid} if (valid := declared_title(title)) else {}),
    }


def _parse_chars(document: Any) -> int:
    """Characters of the text items of a DoclingDocument (headings, paragraphs, list items...)."""
    return sum(len(getattr(item, "text", "") or "") for item, _level in document.iterate_items())


def _annotate(span: Span, result: Any, identity: _Identity | None) -> None:
    """Identity, status and parse length of one `ConversionResult` on its span."""
    if identity is not None:
        span.set_attributes(identity.attributes())
    status = str(getattr(result.status, "value", result.status))
    if status == "failure":
        span.set_status(Status(StatusCode.ERROR, "Docling conversion failed"))
        return
    if status == "skipped":
        span.set_attribute(INGEST_SKIPPED, True)
        return
    try:
        set_parse_chars(span, _parse_chars(result.document))
    except Exception:  # boundary: tracing must never break the conversion
        _log.debug("ingest.parse: could not measure the parsed text", exc_info=True)


@dataclass(slots=True)
class _Entry:
    name: str | None
    identity: _Identity | None
    members_seen: bool = False  # results seen inside it (an archive)


class _Pending:
    """Sources Docling pulled and not yet answered, with results matched to them by file name.

    Fail closed: an archive's members, or any result that does not match the next source, get no
    identity (and every result after the first mismatch, since the pairing is lost).
    """

    def __init__(self) -> None:
        self.entries: deque[_Entry] = deque()
        self.trusted = True

    def register(self, sources: Iterable[Any]) -> Iterator[Any]:
        """Pass `sources` through, noting each one (hashed) as the consumer pulls it."""
        for source in sources:
            name = Path(source).name if isinstance(source, str | Path) else None
            if name is None and isinstance(getattr(source, "name", None), str):
                name = source.name
            self.entries.append(_Entry(name, _identity(source)))
            yield source

    def head(self) -> _Entry | None:
        return self.entries[0] if self.entries and self.trusted else None

    def match(self, file: Any) -> _Identity | None:
        """The identity of the source that produced a result whose input is `file`."""
        name, parent = (
            getattr(file, "name", None),
            getattr(getattr(file, "parent", None), "name", ""),
        )
        while (entry := self.head()) is not None:
            if entry.name is not None and entry.name == name:
                self.entries.popleft()
                return entry.identity
            if entry.name is not None and entry.name == parent:
                entry.members_seen = True  # a member of an archive: stay on the source
                return None
            if entry.members_seen:
                self.entries.popleft()
                continue
            break
        self.trusted = False
        return None


def _traced(results: Iterator[Any], pending: _Pending) -> Iterator[Any]:
    """Yield the conversion results, one `ingest.parse` span per document (its conversion time)."""
    try:
        while True:
            start = time.time_ns()
            try:
                result = next(results)
            except StopIteration:
                return
            except BaseException as exc:
                entry = pending.head()
                found = entry.identity if entry else None
                begin = max(start, found.ready_ns) if found else start
                attrs = found.attributes() if found else {}
                with ingest_span(INGEST_PARSE_SPAN, attributes=attrs, start_time=begin) as span:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                raise
            found = pending.match(result.input.file)
            begin = max(start, found.ready_ns) if found else start
            with ingest_span(INGEST_PARSE_SPAN, start_time=begin) as span:
                _annotate(span, result, found)
            yield result
    finally:
        close = getattr(results, "close", None)
        if callable(close):
            close()


def _convert_all(
    wrapped: Callable[..., Iterator[Any]], _instance: object, args: Any, kwargs: Any
) -> Any:
    """Wrapper of `DocumentConverter.convert_all`: notes the sources lazily, traces the results."""
    pending = _Pending()
    if args:
        args = (pending.register(args[0]), *args[1:])
    else:
        kwargs["source"] = pending.register(kwargs["source"])
    return _traced(wrapped(*args, **kwargs), pending)


def _lazy_load_data(
    wrapped: Callable[..., Iterator[Any]], _instance: object, args: Any, kwargs: Any
) -> Any:
    """Wrapper of `DoclingReader.lazy_load_data`: C1 of the original file on each Document."""
    pending = _Pending()
    given = args[0] if args else kwargs["file_path"]
    many = given if isinstance(given, Iterable) and not isinstance(given, str) else [given]
    if args:
        args = (pending.register(many), *args[1:])
    else:
        kwargs["file_path"] = pending.register(many)
    extra = args[1] if len(args) > 1 else kwargs.get("extra_info")
    documents = wrapped(*args, **kwargs)
    given = extra.get(SOURCE_MODIFIED_AT) if isinstance(extra, dict) else None
    if moment := declared_modified_at(given):
        documents = _read_with_time(documents, moment)
    return _stamped(documents, pending)


def _read_with_time(documents: Iterator[Any], moment: str) -> Iterator[Any]:
    """Pull `documents` (the reader converts while it is pulled) under `source_modified_at`."""
    done = object()
    while True:
        with source_modified_at(moment):
            document = next(documents, done)
        if document is done:
            return
        yield document


def _stamped(documents: Iterator[Any], pending: _Pending) -> Iterator[Any]:
    for document in documents:
        if SOURCE_MODIFIED_AT in document.metadata:  # span only: never on chunks or hashes
            # a copy: the reader puts the caller's own `extra_info` dict on every document
            document.metadata = {
                k: v for k, v in document.metadata.items() if k != SOURCE_MODIFIED_AT
            }
        entry = pending.entries.popleft() if pending.entries else None
        found = entry.identity if entry else None
        if found is not None:
            meta = found.attributes()
            document.metadata = {**meta, **document.metadata}
            hidden = [*meta, *([SOURCE_TITLE] if SOURCE_TITLE in document.metadata else [])]
            document.excluded_embed_metadata_keys = [
                *document.excluded_embed_metadata_keys,
                *hidden,
            ]
            document.excluded_llm_metadata_keys = [*document.excluded_llm_metadata_keys, *hidden]
            # a stable id only from a stable source id: hash ids stay random (content ordinal)
            if found.stable and is_random_id(document.id_):
                document.id_ = found.source_id
        yield document


def install_converter() -> None:
    """Wrap `DocumentConverter.convert_all` (once Docling is imported; idempotent)."""
    with _lock:
        if _CONVERTER not in _installed:
            wrap_function_wrapper(_CONVERTER, "DocumentConverter.convert_all", _convert_all)
            _installed.add(_CONVERTER)


def install_reader() -> None:
    """Wrap `DoclingReader.lazy_load_data` (once its package is imported; idempotent)."""
    with _lock:
        if _READER not in _installed:
            wrap_function_wrapper(_READER, "DoclingReader.lazy_load_data", _lazy_load_data)
            _installed.add(_READER)


def uninstall() -> None:
    """Remove the wrappers that are installed."""
    with _lock:
        if _CONVERTER in _installed and (module := sys.modules.get(_CONVERTER)) is not None:
            unwrap(module.DocumentConverter, "convert_all")
        if _READER in _installed and (module := sys.modules.get(_READER)) is not None:
            unwrap(module.DoclingReader, "lazy_load_data")
        _installed.clear()
        _cache.clear()
