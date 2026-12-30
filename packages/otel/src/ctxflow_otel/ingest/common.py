"""Framework for the ingestion extras: C1 chunk metadata, C2 chunk ids and `ingest.*` spans.

Library-agnostic. The extras (`llamaindex`, ...) call these helpers from the extension points of
their library. Spans carry ids, hashes and lengths only: chunk text is never an attribute. Ids
leave as stored and hashes are plain sha256.
"""

import hashlib
import logging
import os
import re
import threading
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from ctxflow_semconv import (
    CHUNKER_VERSION,
    CHUNKS_COUNT,
    CHUNKS_IDS,
    CHUNKS_TEXT_HASHES,
    EMBED_MODEL,
    ID_MODE,
    INGEST_CHUNK_SPAN,
    INGEST_DELETE_SPAN,
    INGEST_EMBED_SPAN,
    INGEST_OPERATION,
    INGEST_PARSE_SPAN,
    INGEST_RUN_SPAN,
    INGEST_UPSERT_SPAN,
    NAMESPACE_NAME,
    PARSE_CHARS,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_MODIFIED_AT,
    SOURCE_TITLE,
    SOURCE_VERSION,
    IdMode,
    IngestOperation,
)
from opentelemetry import trace
from opentelemetry.trace import Span, Tracer
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._version import dist_version
from ctxflow_otel.identity import _clean_title, current_pipeline_mark
from ctxflow_otel.text import text_hash

__all__ = [
    "NAMESPACE",
    "SOURCE_ROOT_ENV",
    "SOURCE_VERSION_ENV",
    "ChunkSource",
    "chunk_id",
    "delete_span",
    "fallback_source_version",
    "CHUNK_OWNED_KEYS",
    "chunk_metadata",
    "current_source_version",
    "is_random_id",
    "ingest_operation",
    "ingest_span",
    "ingest_tracer",
    "open_parse_span",
    "relative_source",
    "chunk_text_hashes",
    "set_chunks",
    "content_hash",
    "declared_modified_at",
    "declared_title",
    "source_hash",
    "nonempty",
    "source_read_attributes",
    "unversioned_label",
    "set_parse_chars",
    "sha256_file",
    "sha256_hex",
    "source_modified_at",
    "source_modified_at_attributes",
    "source_version",
    "warn_once",
    "warn_unversioned",
]

SOURCE_VERSION_ENV: Final = "CTXFLOW_SOURCE_VERSION"
SOURCE_ROOT_ENV: Final = "CTXFLOW_SOURCE_ROOT"
NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_DNS, NAMESPACE_NAME)  # seed "ctxflow"

_log = logging.getLogger(__name__)
_warn_lock = threading.Lock()
_warned: set[str] = set()
_source_version: ContextVar[str | None] = ContextVar("ctxflow_source_version", default=None)
_source_modified_at: ContextVar[datetime | str | None] = ContextVar(
    "ctxflow_source_modified_at", default=None
)
_RFC3339: Final = re.compile(
    r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:[0-5]\d)", re.ASCII
)


@dataclass(frozen=True, slots=True)
class ChunkSource:
    """The C1 identity of one document at one version."""

    source_id: str
    source_version: str
    source_hash: str
    # Readable title of the document: optional, shown by tools, never part of an id or a hash.
    title: str | None = None


def sha256_hex(data: bytes | str | memoryview) -> str:
    """sha256 of the original document (text is hashed as UTF-8)."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def source_hash(data: bytes | str) -> str:
    """`ctxflow.source_hash` of a document's bytes, a str as UTF-8: plain sha256 (hex)."""
    return sha256_hex(data)


def content_hash(text: str) -> str | None:
    """Hash of a text for the data hashes: sha256 of the normalized text."""
    return text_hash(text)


def nonempty(value: object) -> str | None:
    """`value` if it is a non-empty string (a label or hash read from metadata), else None."""
    return value if isinstance(value, str) and value else None


def sha256_file(path: str | Path) -> str:
    """sha256 of the bytes of a file (read in blocks)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def is_random_id(node_id: str) -> bool:
    """True for a canonical uuid4 string (what LlamaIndex generates when no document id is given).

    Hex digests, uuid5 and the non-canonical forms (braces, urn, no dashes, uppercase) do not
    count. A uuid4 that the user stored as their own `id_` counts as random: the content ordinal
    used for it is stable anyway.
    """
    try:
        return uuid.UUID(node_id).version == 4 and str(uuid.UUID(node_id)) == node_id
    except ValueError:
        return False


def relative_source(path: object) -> str | None:
    """`path` relative to `CTXFLOW_SOURCE_ROOT` (POSIX, extension kept), or None."""
    root = os.environ.get(SOURCE_ROOT_ENV)
    if not root or not isinstance(path, str | Path):
        return None
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return None


@contextmanager
def source_version(value: str) -> Iterator[None]:
    """Label every document ingested inside the block with this source version."""
    token = _source_version.set(value)
    try:
        yield
    finally:
        _source_version.reset(token)


def current_source_version() -> str | None:
    """The version set by `source_version()`, else `CTXFLOW_SOURCE_VERSION`, else None."""
    return _source_version.get() or os.environ.get(SOURCE_VERSION_ENV) or None


@contextmanager
def source_modified_at(value: datetime | str | None) -> Iterator[None]:
    """Say when the document read inside the block changed in its source system.

    `value` is a timezone-aware `datetime` or an RFC 3339 string with offset (`None`: unknown).
    It goes on each `ingest.parse` span opened in the block, so wrap the read of ONE document.
    """
    token = _source_modified_at.set(value)
    try:
        yield
    finally:
        _source_modified_at.reset(token)


def _rfc3339(value: object) -> str | None:
    """`value` as RFC 3339 with offset, if it is an aware datetime or such a string, else None."""
    try:
        if isinstance(value, datetime):
            offset = value.utcoffset()
            if offset is None:
                return None
            # RFC 3339 offsets stop at minutes (old local mean times have seconds).
            if offset.total_seconds() % 60:
                value = value.astimezone(UTC)
            return value.isoformat()
        if isinstance(value, str):
            text = value.strip().upper()
            if _RFC3339.fullmatch(text):
                datetime.fromisoformat(text)  # rejects dates and offsets that do not exist
                return text
    except Exception:  # boundary: a bad value must never break the ingestion
        return None
    return None


def declared_modified_at(value: object) -> str | None:
    """`value` as `ctxflow.source_modified_at`, or None if it is not given (`None`) or not valid.

    A value that is present but not valid is reported with a warning logged once.
    """
    if value is None:
        return None
    if moment := _rfc3339(value):
        return moment
    warn_once(
        SOURCE_MODIFIED_AT,
        "Ignoring %s (%s): the value cannot be used (expected a timezone-aware datetime or "
        "a string like 2026-01-02T03:04:05Z)",
        SOURCE_MODIFIED_AT,
        type(value).__name__,
    )
    return None


def source_modified_at_attributes(value: object) -> dict[str, str]:
    """`ctxflow.source_modified_at` of `value` for your own span; `{}` if unknown or not valid."""
    moment = declared_modified_at(value)
    return {} if moment is None else {SOURCE_MODIFIED_AT: moment}


def chunk_id(source_id: str, source_version: str, chunker_version: str, ordinal: int | str) -> str:
    """Deterministic chunk id (C2): uuid5 of the chunk's coordinates, as a string.

    `ordinal` is `<doc_id>:<i>` (position within a document with a stable id) or a plain per-source
    position (documents with random ids).
    """
    return str(uuid.uuid5(NAMESPACE, f"{source_id}|{source_version}|{chunker_version}|{ordinal}"))


def fallback_source_version(content_hash: str) -> str:
    """Version label derived from a content hash (used when no version is known): `h:<12 hex>`."""
    return f"h:{content_hash[:12]}"


UNVERSIONED: Final = "unversioned"


def unversioned_label(page_hashes: Sequence[str]) -> str:
    """`h:<12 hex>` of the page hashes, or `unversioned` without them."""
    if not page_hashes or not all(page_hashes):
        return UNVERSIONED
    return fallback_source_version(sha256_hex("|".join(page_hashes)))


def warn_once(key: str, message: str, *args: object) -> None:
    """Log a warning the first time `key` is seen in this process."""
    with _warn_lock:
        if key in _warned:
            return
        _warned.add(key)
    _log.warning(message, *args)


def warn_unversioned(source_id: str) -> None:
    """Log, once per process, that a source has no explicit version and got a content-hash one."""
    warn_once(
        "unversioned",
        "No source version for %s (and maybe others): using a content-hash version `h:<hash>`. "
        "Set CTXFLOW_SOURCE_VERSION, `source_version()` or the `ctxflow.source_version` "
        "document metadata to label them",
        source_id,
    )


def declared_title(*candidates: object) -> str | None:
    """The first valid `ctxflow.source_title` among `candidates` (metadata values, in precedence).

    A valid title is text that is not empty once trimmed. A value that is present but not
    valid is skipped, with a warning logged once.
    """
    for value in candidates:
        if value is None:
            continue
        if title := _clean_title(value):
            return title
        warn_once(
            SOURCE_TITLE,
            "Ignoring %s (%s): not non-empty text",
            SOURCE_TITLE,
            f"{len(value)} characters" if isinstance(value, str) else type(value).__name__,
        )
    return None


# Keys `chunk_metadata` owns: a stamp clears them when it does not set them (an inherited hash
# or an invalid title must not stay on the chunk).
CHUNK_OWNED_KEYS: Final = (SOURCE_HASH, SOURCE_TITLE)


def chunk_metadata(
    source: ChunkSource,
    chunker_version: str,
    *,
    id_mode: IdMode = IdMode.DEFAULT,
    embed_model: str | None = None,
) -> dict[str, str]:
    """C1 (and C2 `id_mode`) metadata for a chunk, with the registry keys."""
    meta = {
        SOURCE_ID: source.source_id,
        SOURCE_VERSION: source.source_version,
        CHUNKER_VERSION: chunker_version,
        ID_MODE: id_mode.value,
    }
    if source.source_hash:
        meta[SOURCE_HASH] = source.source_hash
    if title := _clean_title(source.title):
        meta[SOURCE_TITLE] = title
    if embed_model is not None:
        meta[EMBED_MODEL] = embed_model
    return meta


def ingest_tracer() -> Tracer:
    """Tracer of the ingestion extras (resolved on use, so it follows the global provider)."""
    return trace.get_tracer("ctxflow_otel.ingest", dist_version("ctxflow-otel"))


# One parse is one span: an extra that finds one open joins it instead of opening its own.
_open_parse: ContextVar[Span | None] = ContextVar("ctxflow_open_parse_span", default=None)


def open_parse_span() -> Span | None:
    """The `ingest.parse` span open around this code (opened by `ingest_span`), if any."""
    return _open_parse.get()


_OPERATION_OF_SPAN: Final = {
    INGEST_RUN_SPAN: IngestOperation.RUN,
    INGEST_PARSE_SPAN: IngestOperation.PARSE,
    INGEST_CHUNK_SPAN: IngestOperation.CHUNK,
    INGEST_EMBED_SPAN: IngestOperation.EMBED,
    INGEST_UPSERT_SPAN: IngestOperation.UPSERT,
    INGEST_DELETE_SPAN: IngestOperation.DELETE,
}


def ingest_operation(name: str) -> dict[str, AttributeValue]:
    """The `ctxflow.ingest.operation` attribute of the `ingest.*` span `name` (`{}` if not one)."""
    operation = _OPERATION_OF_SPAN.get(name)
    return {} if operation is None else {INGEST_OPERATION: operation.value}


@contextmanager
def ingest_span(
    name: str,
    source: ChunkSource | None = None,
    *,
    chunker_version: str | None = None,
    embed_model: str | None = None,
    id_mode: IdMode | None = None,
    attributes: dict[str, AttributeValue] | None = None,
    start_time: int | None = None,
    parent: Span | None = None,
) -> Iterator[Span]:
    """Current span `name` (one of the `ingest.*` spans) with `ctxflow.ingest.operation` and the
    source and version attributes that are given. An `ingest.parse` span also takes the time of an
    enclosing `source_modified_at()` block.

    `parent` is the span to hang from (default: the current one); `start_time` (ns) backdates the
    span. Inside a `pipeline()` block the span also carries the pipeline id, name and
    parent. An exception inside the block marks the span as an error and propagates.
    """
    attrs: dict[str, AttributeValue] = ingest_operation(name)
    attrs.update(current_pipeline_mark())
    if source is not None:
        attrs[SOURCE_ID] = source.source_id
        attrs[SOURCE_VERSION] = source.source_version
        if source.source_hash:
            attrs[SOURCE_HASH] = source.source_hash
        if title := _clean_title(source.title):
            attrs[SOURCE_TITLE] = title
    if chunker_version is not None:
        attrs[CHUNKER_VERSION] = chunker_version
    if embed_model is not None:
        attrs[EMBED_MODEL] = embed_model
    if id_mode is not None:
        attrs[ID_MODE] = id_mode.value
    if name == INGEST_PARSE_SPAN:
        attrs.update(source_modified_at_attributes(_source_modified_at.get()))
    attrs.update(attributes or {})
    with ingest_tracer().start_as_current_span(
        name,
        attributes=attrs,
        start_time=start_time,
        context=trace.set_span_in_context(parent) if parent is not None else None,
    ) as span:
        token = _open_parse.set(span) if name == INGEST_PARSE_SPAN else None
        try:
            yield span
        finally:
            if token is not None:
                _open_parse.reset(token)


def chunk_text_hashes(texts: Iterable[str | None]) -> list[str]:
    """`text_hash` of each chunk text as stored; `""` where there is none."""
    return [text_hash(t or "") or "" for t in texts]


def set_chunks(span: Span, ids: Sequence[str], hashes: Sequence[str] | None = None) -> None:
    """Record the count, the ids and the text hashes of chunks; never the text.

    The ids leave as stored. `hashes` is from `chunk_text_hashes`, same order as `ids`.
    """
    span.set_attribute(CHUNKS_COUNT, len(ids))
    span.set_attribute(CHUNKS_IDS, list(ids))
    if hashes is not None and len(hashes) == len(ids) and any(hashes):
        span.set_attribute(CHUNKS_TEXT_HASHES, list(hashes))


def source_read_attributes(
    source_id: str, source_hash: str, version: str | None = None
) -> dict[str, AttributeValue]:
    """C1 of a document the pipeline just read: its version is the one in force now.

    The version is `version`, else `source_version()` / `CTXFLOW_SOURCE_VERSION`, else
    `unversioned_label` of the one page `source_hash`. Emitted on every read, changed or not.
    """
    attrs: dict[str, AttributeValue] = {
        SOURCE_ID: source_id,
        SOURCE_VERSION: version or current_source_version() or unversioned_label([source_hash]),
    }
    if source_hash:
        attrs[SOURCE_HASH] = source_hash
    return attrs


def set_parse_chars(span: Span, chars: int) -> None:
    """Record the length of the parsed text (size only)."""
    span.set_attribute(PARSE_CHARS, chars)


@contextmanager
def delete_span(source: ChunkSource, chunk_ids: Sequence[str]) -> Iterator[Span]:
    """`ingest.delete` span: these chunk ids leave the index; `[]`: the source document is gone."""
    with ingest_span(INGEST_DELETE_SPAN, source) as span:
        set_chunks(span, chunk_ids)
        yield span
