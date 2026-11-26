"""Framework for the ingestion extras: C1 chunk metadata, C2 chunk ids and `ingest.*` spans.

Library-agnostic. The extras (`llamaindex`, ...) call these helpers from the extension points of
their library. Spans carry ids, hashes and lengths only: chunk text is never an attribute (and the
custody filters content keys anyway). Ids and hashes follow the custody mode (`hashing()`).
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
from importlib.metadata import version
from pathlib import Path
from typing import Final

from ctxflow_semconv import (
    CHUNKER_VERSION,
    CHUNKS_COUNT,
    CHUNKS_IDS,
    CHUNKS_TEXT_HASHES,
    EMBED_MODEL,
    ID_MODE,
    NAMESPACE_NAME,
    PARSE_CHARS,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
    CustodyMode,
    IdMode,
)
from opentelemetry import trace
from opentelemetry.trace import Span, Tracer
from opentelemetry.util.types import AttributeValue

from ctxflow_otel.config import custody_mode
from ctxflow_otel.distro import installed
from ctxflow_otel.text import LEGACY_MARKERS, Hashing, is_keyed

__all__ = [
    "NAMESPACE",
    "SOURCE_ROOT_ENV",
    "SOURCE_VERSION_ENV",
    "ChunkSource",
    "chunk_id",
    "fallback_source_version",
    "CHUNK_OWNED_KEYS",
    "chunk_metadata",
    "current_source_version",
    "is_random_id",
    "ingest_span",
    "ingest_tracer",
    "relative_source",
    "hash_hex",
    "hashing",
    "own_label",
    "own_source_hash",
    "chunk_text_hashes",
    "set_chunks",
    "content_hash",
    "source_hash",
    "source_hash_file",
    "source_read_attributes",
    "unversioned_label",
    "set_parse_chars",
    "sha256_file",
    "sha256_hex",
    "source_version",
    "warn_once",
    "warn_unversioned",
]

SOURCE_VERSION_ENV: Final = "CTXFLOW_SOURCE_VERSION"
SOURCE_ROOT_ENV: Final = "CTXFLOW_SOURCE_ROOT"
# A content-derived label: `h:<12 hex>` (plain) or `k:<key id>:<12 hex>` (keyed, ADR-014).
_LABEL: Final = re.compile(r"h:[0-9a-f]{12}|k:[0-9a-f]{8}:[0-9a-f]{12}")
# A keyed value `k:<key id>:<hex>`.
_KEYED: Final = re.compile(r"k:([0-9a-f]{8}):([0-9a-f]+)")
NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_DNS, NAMESPACE_NAME)  # ADR-012: seed "ctxflow"

_log = logging.getLogger(__name__)
_warn_lock = threading.Lock()
_warned: set[str] = set()
_source_version: ContextVar[str | None] = ContextVar("ctxflow_source_version", default=None)


@dataclass(frozen=True, slots=True)
class ChunkSource:
    """The C1 identity of one document at one version."""

    source_id: str
    source_version: str
    source_hash: str


def sha256_hex(data: bytes | str | memoryview) -> str:
    """sha256 of the original document (text is hashed as UTF-8)."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def source_hash(data: bytes | str) -> str | None:
    """`ctxflow.source_hash` of a document's bytes, a str as UTF-8 (rule: `Hashing.data`)."""
    return hashing().data(data)


def content_hash(text: str) -> str | None:
    """Hash of a text for the data and action hashes (rule: `Hashing.text`)."""
    return hashing().text(text) or None


def source_hash_file(path: str | Path) -> str | None:
    """`source_hash` of the bytes of a file (read in blocks)."""
    digest = hashing().digest()
    if digest is None:
        return None
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return hashing().finish(digest)


def own_source_hash(given: object) -> str | None:
    """A `source_hash` read from metadata, only when this SDK may use it as its own.

    With the key only a value keyed with it (`k:<key id>:...`, from any process): one inherited
    from an earlier run without the key may be a plain sha256, so the caller recomputes it. With
    custody and no key none (no hash leaves). With `off` and no key the value as it is.
    """
    if not isinstance(given, str) or not given:
        return None
    rule = hashing()
    if rule.key:
        return given if is_keyed(given, rule.key) else None
    return None if rule.custody else given


def own_label(label: object) -> str | None:
    """A version or source label read from metadata, by the `own_source_hash` rule.

    Only a content-derived label (`h:<12 hex>`, `k:<key id>:<12 hex>`) is checked; any other label
    is the user's own. With the key only a label keyed with it is kept.
    """
    if not isinstance(label, str) or not label:
        return None
    if not _LABEL.fullmatch(label):
        return label
    rule = hashing()
    if rule.key:
        return label if is_keyed(label, rule.key, 12) else None
    return None if rule.custody else label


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


def chunk_id(source_id: str, source_version: str, chunker_version: str, ordinal: int | str) -> str:
    """Deterministic chunk id (C2): uuid5 of the chunk's coordinates, as a string.

    `ordinal` is `<doc_id>:<i>` (position within a document with a stable id) or a plain per-source
    position (documents with random ids).
    """
    return str(uuid.uuid5(NAMESPACE, f"{source_id}|{source_version}|{chunker_version}|{ordinal}"))


def hash_hex(digest: str) -> str:
    """The hex digest of a hash value: without the `k:<key id>:` prefix of a keyed one."""
    found = _KEYED.fullmatch(digest)
    return found[2] if found else digest


def fallback_source_version(content_hash: str) -> str:
    """Version label derived from a content hash (used when no version is known): `h:<12 hex>`,
    or `k:<key id>:<12 hex>` for a keyed hash."""
    found = _KEYED.fullmatch(content_hash)
    if found:  # a keyed hash gives a keyed label
        return f"k:{found[1]}:{found[2][:12]}"
    return f"h:{content_hash[:12]}"


UNVERSIONED: Final = "unversioned"


def unversioned_label(page_hashes: Sequence[str]) -> str:
    """`h:<12 hex>` of the page hashes (`k:<key id>:<12 hex>` when they are keyed with one key), or
    `unversioned` without them (custody, no key)."""
    if not page_hashes or not all(page_hashes):
        return UNVERSIONED
    digest = sha256_hex("|".join(page_hashes))
    ids = {found[1] if (found := _KEYED.fullmatch(h)) else "" for h in page_hashes}
    if len(ids) == 1 and "" not in ids:  # derived from values keyed with one key: keyed label
        return f"k:{ids.pop()}:{digest[:12]}"
    return fallback_source_version(digest)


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


# Keys `chunk_metadata` owns: a stamp clears them when it does not set them (an inherited hash or
# marker must not stay on the chunk).
CHUNK_OWNED_KEYS: Final = (SOURCE_HASH, *LEGACY_MARKERS)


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
    if embed_model is not None:
        meta[EMBED_MODEL] = embed_model
    return meta


def ingest_tracer() -> Tracer:
    """Tracer of the ingestion extras (resolved on use, so it follows the global provider)."""
    return trace.get_tracer("ctxflow_otel.ingest", version("ctxflow-otel"))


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
    """Current span `name` (one of the `ingest.*` spans) with the C1/C2 attributes that are given.

    `parent` is the span to hang from (default: the current one); `start_time` (ns) backdates the
    span. An exception inside the block marks the span as an error and propagates.
    """
    attrs: dict[str, AttributeValue] = {}
    if source is not None:
        attrs[SOURCE_ID] = source.source_id
        attrs[SOURCE_VERSION] = source.source_version
        if source.source_hash:
            attrs[SOURCE_HASH] = source.source_hash
    if chunker_version is not None:
        attrs[CHUNKER_VERSION] = chunker_version
    if embed_model is not None:
        attrs[EMBED_MODEL] = embed_model
    if id_mode is not None:
        attrs[ID_MODE] = id_mode.value
    attrs.update(attributes or {})
    with ingest_tracer().start_as_current_span(
        name,
        attributes=attrs,
        start_time=start_time,
        context=trace.set_span_in_context(parent) if parent is not None else None,
    ) as span:
        yield span


def hashing() -> Hashing:
    """The id and hash rule in force: the mode and key `init()` was given, else the env.

    The key is the one `init()` was given, else `CTXFLOW_HMAC_KEY`. Without `init()` the mode is
    `CTXFLOW_CUSTODY`; an invalid value counts as `on` (fail closed).
    """
    active = installed()
    key = (active[1].hmac_key if active is not None else None) or os.environ.get("CTXFLOW_HMAC_KEY")
    if active is not None:
        mode = active[1].custody
    else:
        try:
            mode = custody_mode(os.environ.get("CTXFLOW_CUSTODY", ""))
        except ValueError:
            warn_once("custody-mode", "Invalid CTXFLOW_CUSTODY: ids and hashes follow `on`")
            mode = CustodyMode.ON
    return Hashing(key.encode("utf-8") if key else None, mode is not CustodyMode.OFF)


def chunk_text_hashes(texts: Iterable[str | None]) -> list[str]:
    """`text_hash` of each chunk text as stored (see `Hashing.text`); `""` where there is none."""
    rule = hashing()
    return [rule.text(t) for t in texts]


def set_chunks(span: Span, ids: Sequence[str], hashes: Sequence[str] | None = None) -> None:
    """Record the count, the ids and the text hashes of chunks; never the text.

    With custody, chunk ids can derive from the text, so only `id_hash(id)` leaves, and without a
    key there are no ids (and no hashes). Without custody (ADR-014) the ids leave as stored.
    `hashes` is from `chunk_text_hashes`, same order as `ids`.
    """
    span.set_attribute(CHUNKS_COUNT, len(ids))
    rule = hashing()
    if not rule.exports:
        return
    span.set_attribute(CHUNKS_IDS, [rule.item_id(i) for i in ids])
    if hashes is not None and len(hashes) == len(ids) and any(hashes):
        span.set_attribute(CHUNKS_TEXT_HASHES, list(hashes))


def source_read_attributes(
    source_id: str, source_hash: str, version: str | None = None
) -> dict[str, AttributeValue]:
    """C1 of a document the pipeline just read: its version is the one in force now (ADR-013).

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
