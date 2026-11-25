"""Chunk text identity: the one normalization and keyed hash both sides of the index use (ADR-013).

The write side (ingestion) hashes the text it stores and the read side (retrieval) hashes the text
the vector store returned. Both must give the same value for the same chunk, so both call
`text_hash` with the customer's key (`CTXFLOW_HMAC_KEY`): the hash is an HMAC-SHA256, so ctxflow
cannot test a guessed text against it. Without a key there is no hash at all. Pinned by the
vectors in `ctxflow-semconv` (`text-hash.json`).
"""

import hashlib
import hmac
import re
import unicodedata
from typing import Final

__all__ = ["as_id", "id_hash", "normalize_text", "text_hash"]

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
