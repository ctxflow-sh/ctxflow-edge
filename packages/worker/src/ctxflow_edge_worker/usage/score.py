"""`lexical-overlap-v1`: moved to `ctxflow_otel.usage.score` (the SDK scores usage now)."""

from ctxflow_otel.usage.score import (
    DEFAULT_THRESHOLD,
    METHOD,
    SHINGLE,
    ItemScore,
    lexical_overlap,
    score_items,
    shingles,
    words,
)

__all__ = [
    "DEFAULT_THRESHOLD",
    "METHOD",
    "SHINGLE",
    "ItemScore",
    "lexical_overlap",
    "score_items",
    "shingles",
    "words",
]
