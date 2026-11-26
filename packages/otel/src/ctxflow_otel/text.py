"""Chunk text identity: the one normalization and hash both sides of the index use (ADR-013).

The write side (ingestion) hashes the text it stores and the read side (retrieval) hashes the text
the vector store returned. Both must give the same value for the same chunk, so both use the same
rule: sha256 of the normalized text, without a key (ADR-016). Pinned by the vectors in
`ctxflow-semconv` (`text-hash.json`, `source-hash.json`).
"""

import hashlib
import re
import unicodedata
from typing import Final

__all__ = ["as_id", "normalize_text", "text_hash"]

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


def text_hash(text: str) -> str | None:
    """sha256 (hex) of the UTF-8 bytes of `normalize_text(text)`; None if nothing is left."""
    normalized = normalize_text(text)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8", "surrogatepass")).hexdigest()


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
