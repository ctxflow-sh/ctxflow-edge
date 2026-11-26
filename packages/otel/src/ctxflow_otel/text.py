"""Chunk text identity: the one normalization and hash both sides of the index use (ADR-013/014).

The write side (ingestion) hashes the text it stores and the read side (retrieval) hashes the text
the vector store returned. Both must give the same value for the same chunk, so both use the same
`Hashing`. With custody (`CTXFLOW_CUSTODY=on` or `collector`) the hash is an HMAC-SHA256 under the
customer's key (`CTXFLOW_HMAC_KEY`), so ctxflow cannot test a guessed text against it, and without
a key there is no hash at all. Without custody (`off`, the default) the text itself leaves, so the
hash is a plain sha256, or the HMAC when a key is set (the same value as with custody). Pinned by
the vectors in `ctxflow-semconv` (`text-hash.json`, `source-hash.json`).
"""

import hashlib
import hmac
import re
import unicodedata
from dataclasses import dataclass
from typing import Final, Protocol

__all__ = [
    "Digest",
    "Hashing",
    "as_id",
    "id_hash",
    "normalize_text",
    "plain_text_hash",
    "text_hash",
    "KEY_ID_INPUT",
    "LEGACY_MARKERS",
    "is_keyed",
    "key_id",
    "keyed",
]

# Unicode `White_Space` as an explicit class: `\s` differs between regex engines (Go's is ASCII).
_WHITE_SPACE: Final = (
    *range(0x09, 0x0E),
    0x20,
    0x85,
    0xA0,
    0x1680,
    *range(0x2000, 0x200B),
    0x2028,
    0x2029,
    0x202F,
    0x205F,
    0x3000,
)
_WHITESPACE: Final = re.compile("[" + "".join(f"\\u{cp:04x}" for cp in _WHITE_SPACE) + "]+")


def normalize_text(text: str) -> str:
    """Unicode NFC, every run of Unicode whitespace as one space, trimmed. Case is kept."""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFC", text)).strip(" ")


def text_hash(text: str, key: bytes | None) -> str | None:
    """HMAC-SHA256 (hex) of the UTF-8 bytes of `normalize_text(text)` under `key`.

    `None` if there is no key (never an unkeyed hash) or nothing is left after normalization.
    """
    normalized = normalize_text(text)
    if not key or not normalized:
        return None
    data = normalized.encode("utf-8", "surrogatepass")
    return keyed(key, hmac.new(key, data, hashlib.sha256).hexdigest())


def id_hash(item_id: str, key: bytes | None) -> str | None:
    """The pseudonym of a chunk id as the store holds it: `keyed` HMAC-SHA256 of its UTF-8 bytes.

    None without a key or id. An id that already is a pseudonym under `key` is returned as it is,
    so pseudonymizing twice gives the same value.
    """
    if not key or not item_id:
        return None
    if is_keyed(item_id, key):
        return item_id
    return keyed(
        key, hmac.new(key, item_id.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()
    )


# Span and metadata markers of earlier builds: keyed values now carry the key id instead, so these
# are never exported and a chunk stamp clears them.
LEGACY_MARKERS: Final = ("ctxflow.custody.ids", "ctxflow.custody.hashes")

# Input of the key id: an HMAC of this constant under the key names the key without revealing it.
KEY_ID_INPUT: Final = b"ctxflow.key-id.v1"
_KEY_ID_LEN: Final = 8
_HEX: Final = re.compile(r"[0-9a-f]+")


def key_id(key: bytes) -> str:
    """The id of a customer key: the first 8 hex of HMAC-SHA256(key, `KEY_ID_INPUT`)."""
    return hmac.new(key, KEY_ID_INPUT, hashlib.sha256).hexdigest()[:_KEY_ID_LEN]


def keyed(key: bytes, digest_hex: str) -> str:
    """A value derived with the key, in its recognizable form `k:<key id>:<hex>` (ADR-014)."""
    return f"k:{key_id(key)}:{digest_hex}"


def is_keyed(value: object, key: bytes | None, length: int = 64) -> bool:
    """True if `value` is `k:<id of key>:<length lowercase hex>` (a value keyed with `key`)."""
    if not key or not isinstance(value, str):
        return False
    prefix = f"k:{key_id(key)}:"
    rest = value[len(prefix) :]
    return value.startswith(prefix) and len(rest) == length and bool(_HEX.fullmatch(rest))


def plain_text_hash(text: str) -> str | None:
    """sha256 (hex) of the UTF-8 bytes of `normalize_text(text)`; None if nothing is left."""
    normalized = normalize_text(text)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8", "surrogatepass")).hexdigest()


class Digest(Protocol):
    """An incremental hash (`hashlib` or `hmac` object)."""

    def update(self, data: bytes, /) -> None:
        """Add bytes."""

    def hexdigest(self) -> str:
        """The digest as lowercase hex."""


@dataclass(frozen=True, slots=True)
class Hashing:
    """How chunk ids and content hashes leave the process (ADR-013, ADR-014).

    With `custody` (`CTXFLOW_CUSTODY=on` or `collector`) every value is keyed: an id leaves as its
    HMAC pseudonym (`id_hash`), a hash is an HMAC under `key`, and without a key neither leaves.
    Without custody (`off`) an id leaves as the store holds it (`as_id`), and a hash is the HMAC
    under `key` when one is set (so hashes are the same in every mode), else a plain sha256.
    Every keyed value has the form `k:<key id>:<hex>` (`keyed`), so any process recognizes it.
    """

    key: bytes | None = None
    custody: bool = True

    @property
    def exports(self) -> bool:
        """True if ids and hashes can leave at all (a key is set, or custody is off)."""
        return bool(self.key) or not self.custody

    def item_id(self, value: object) -> str:
        """The exported form of a chunk id (`as_id` rule); `""` if there is none."""
        item_id = as_id(value)
        if not self.custody:
            return item_id
        return id_hash(item_id, self.key) or ""

    def text(self, text: str | None) -> str:
        """The exported hash of a chunk text (normalized); `""` if there is none."""
        if not text:
            return ""
        if self.key or self.custody:
            return text_hash(text, self.key) or ""
        return plain_text_hash(text) or ""

    def digest(self) -> Digest | None:
        """An incremental hash of raw bytes (`source_hash`), or None if no hash may leave."""
        if self.key:
            return hmac.new(self.key, b"", hashlib.sha256)
        return None if self.custody else hashlib.sha256()

    def data(self, data: bytes | str) -> str | None:
        """Hash of the raw bytes of a document (a string as UTF-8), or None (see `digest`)."""
        digest = self.digest()
        if digest is None:
            return None
        digest.update(data.encode("utf-8", "surrogatepass") if isinstance(data, str) else data)
        return self.finish(digest)

    def finish(self, digest: Digest) -> str:
        """The exported form of a finished `digest`: `keyed` with the key, plain hex without."""
        return keyed(self.key, digest.hexdigest()) if self.key else digest.hexdigest()


def as_id(value: object) -> str:
    """A chunk id as the store holds it, the one rule on every path: no trimming.

    A non-empty string as it is, an integer as its decimal digits; anything else (a boolean, a
    float, a list, a missing value) is no id: `""`.
    """
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    return value if isinstance(value, str) else ""
