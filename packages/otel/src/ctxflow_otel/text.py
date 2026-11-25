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
import threading
import unicodedata
from collections import OrderedDict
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
    "vouch",
    "vouched",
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
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def id_hash(item_id: str, key: bytes | None) -> str | None:
    """HMAC-SHA256 (hex) of a chunk id as the store holds it: its pseudonym; None without a key."""
    if not key or not item_id:
        return None
    return hmac.new(key, item_id.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()


# Keyed values this process computed (ids, hashes, labels): the only ones the SDK vouches for when
# it marks a span keyed (see `ctxflow_otel.seal`). Bounded: the oldest go first.
_VOUCHED: OrderedDict[str, None] = OrderedDict()
_VOUCHED_MAX: Final = 262_144
_VOUCHED_LOCK = threading.Lock()


def vouch(value: str) -> str:
    """Remember `value` as a keyed value computed in this process; returns it."""
    if value:
        with _VOUCHED_LOCK:
            _VOUCHED[value] = None
            _VOUCHED.move_to_end(value)
            while len(_VOUCHED) > _VOUCHED_MAX:
                _VOUCHED.popitem(last=False)
    return value


def vouched(value: object) -> bool:
    """True if `value` is a keyed value this process computed (see `vouch`)."""
    if not isinstance(value, str) or not value:
        return False
    with _VOUCHED_LOCK:
        return value in _VOUCHED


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
        return vouch(id_hash(item_id, self.key) or "")

    def text(self, text: str | None) -> str:
        """The exported hash of a chunk text (normalized); `""` if there is none."""
        if not text:
            return ""
        if self.key or self.custody:
            return vouch(text_hash(text, self.key) or "")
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
        return vouch(digest.hexdigest()) if self.key else digest.hexdigest()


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
