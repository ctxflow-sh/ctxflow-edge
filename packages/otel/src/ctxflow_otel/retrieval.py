"""Read-side item identity (ADR-013): the id and the text hash of each item a retrieval returned.

Measured on the retrieval span itself, which holds what the vector store returned: reranker,
compressor and snippet steps run after it and have their own spans (`reranker.output_documents`,
which this module never reads). With custody only the id and the hash leave the process, the text
does not; without custody (ADR-014) the text leaves too, and the id and the hash are what the core
joins on.
"""

import json
from collections.abc import Mapping
from typing import Final

from ctxflow_semconv import (
    RETRIEVAL_ITEM_HASHES,
    RETRIEVAL_ITEM_IDS,
    RETRIEVAL_ITEM_VERIFIABLE,
)
from opentelemetry.util.types import AnyValue, AttributeValue

from ctxflow_otel.text import Hashing, as_id

__all__ = ["item_identity"]

_DOC_KEY: Final = "retrieval.documents."
_GENAI_KEY: Final = "gen_ai.retrieval.documents"
_FIELD: Final = ".document."


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _indexed(attrs: Mapping[str, AnyValue]) -> list[tuple[str, str | None]]:
    """`(id, text)` per document index seen in `retrieval.documents.<i>.document.*`, in order.

    An index that has only other keys (a score, metadata) is still a document: no id, no text.
    """
    fields: dict[int, dict[str, object]] = {}
    for key, value in attrs.items():
        if not key.startswith(_DOC_KEY):
            continue
        index, _, rest = key[len(_DOC_KEY) :].partition(_FIELD)
        if index.isdigit() and rest:
            fields.setdefault(int(index), {})[rest] = value
    return [(as_id(f.get("id")), _text(f.get("content"))) for _, f in sorted(fields.items())]


def _genai(raw: AnyValue) -> list[tuple[str, str | None]]:
    parsed: object = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(parsed, list):
        return []
    return [
        (as_id(e.get("id")), _text(e.get("content")) or _text(e.get("text")))
        if isinstance(e, dict)
        else ("", None)
        for e in parsed
    ]


def item_identity(attrs: Mapping[str, AnyValue], hashing: Hashing) -> dict[str, AttributeValue]:
    """The `ctxflow.retrieval.item_*` attributes of a span, or `{}` if it returned no items.

    Per item, in order: its id as `hashing` exports it (`""` if none), the hash of its normalized
    text (`""` if none) and whether it is verifiable (it has either). With custody and without a
    key every id is `""`, `item_hashes` is left out and no item is verifiable. A span that already
    carries `ctxflow.retrieval.item_ids` is left as it is.
    """
    if RETRIEVAL_ITEM_IDS in attrs:
        return {}
    items = _indexed(attrs) or _genai(attrs.get(_GENAI_KEY))
    if not items:
        return {}
    ids = [hashing.item_id(item_id) for item_id, _ in items]
    hashes = [hashing.text(text) for _, text in items]
    out: dict[str, AttributeValue] = {
        RETRIEVAL_ITEM_IDS: ids,  # one entry per document; `""` for all when none may leave
        RETRIEVAL_ITEM_VERIFIABLE: [bool(i) or bool(h) for i, h in zip(ids, hashes, strict=True)],
    }
    if hashing.exports:  # with custody, text hashes are keyed too: none without the key
        out[RETRIEVAL_ITEM_HASHES] = hashes
    return out
