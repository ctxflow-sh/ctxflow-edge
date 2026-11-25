"""Chunk text identity: the one normalization and hash both sides of the index use (ADR-013).

The write side (ingestion) hashes the text it stores and the read side (retrieval) hashes the text
the vector store returned. Both must give the same value for the same chunk, so both call
`text_hash`. Pinned by the vectors in `ctxflow-semconv` (`text-hash.json`).
"""

import hashlib
import re
import unicodedata
from typing import Final

__all__ = ["normalize_text", "text_hash"]

# Unicode `White_Space` as an explicit class: `\s` differs between regex engines (Go's is ASCII).
_WHITESPACE: Final = re.compile("[\t\n\x0b\x0c\r \x85\xa0  -     　]+")


def normalize_text(text: str) -> str:
    """Unicode NFC, every run of Unicode whitespace as one space, trimmed. Case is kept."""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFC", text)).strip(" ")


def text_hash(text: str) -> str | None:
    """sha256 hex of the UTF-8 bytes of `normalize_text(text)`; `None` if nothing is left."""
    normalized = normalize_text(text)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8", "surrogatepass")).hexdigest()
