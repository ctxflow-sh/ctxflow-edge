"""`lexical-overlap-v1`: pure, typed scoring of retrieved items against an answer."""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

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

METHOD: Final = "lexical-overlap-v1"
DEFAULT_THRESHOLD: Final = 0.2
SHINGLE: Final = 3  # words per shingle
_WORD: Final = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class ItemScore:
    """Score of one retrieved item. `used` is `score >= threshold`."""

    item_id: str
    score: float
    used: bool


def words(text: str) -> list[str]:
    """Lowercase, strip accents and split into alphanumeric words."""
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return _WORD.findall(plain)


def shingles(tokens: list[str], size: int = SHINGLE) -> set[tuple[str, ...]]:
    """All runs of `size` consecutive words (the whole text if it is shorter)."""
    if len(tokens) <= size:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i : i + size]) for i in range(len(tokens) - size + 1)}


def lexical_overlap(answer: str, item_text: str) -> float:
    """Share of the answer's word 3-grams that also occur in the item text (0..1).

    Asymmetric on purpose (the answer is short, the item long). Case and accents are normalised.
    """
    answer_shingles = shingles(words(answer))
    if not answer_shingles:
        return 0.0
    return len(answer_shingles & shingles(words(item_text))) / len(answer_shingles)


def score_items(
    answer: str, items: Iterable[tuple[str, str]], threshold: float = DEFAULT_THRESHOLD
) -> list[ItemScore]:
    """Score each `(item id, item text)` against `answer`; scores are rounded to 4 decimals."""
    answer_shingles = shingles(words(answer))
    scored: list[ItemScore] = []
    for item_id, text in items:
        score = (
            round(len(answer_shingles & shingles(words(text))) / len(answer_shingles), 4)
            if answer_shingles
            else 0.0
        )
        scored.append(ItemScore(item_id, score, score >= threshold))
    return scored
