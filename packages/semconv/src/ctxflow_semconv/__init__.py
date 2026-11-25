"""ctxflow semantic conventions: C1-C7 constants, JSON Schema and dialect maps."""

import re
from functools import lru_cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Final

from ctxflow_semconv._generated import *  # noqa: F403
from ctxflow_semconv._generated import DIALECTS, ID_KEY_PATTERNS, ContentKind
from ctxflow_semconv._generated import __all__ as _generated_all

__all__ = [
    *_generated_all,
    "adapter_schema",
    "attributes_schema",
    "conformance_vectors",
    "content_kind",
    "is_content_key",
    "is_id_key",
]

_MATCHERS: Final[tuple[tuple[re.Pattern[str], ContentKind], ...]] = tuple(
    (re.compile(c.regex), c.kind) for d in DIALECTS for c in d.content
)


def attributes_schema() -> Traversable:
    """Path to the JSON Schema of a span's `attributes` object."""
    return files(__package__).joinpath("schema", "ctxflow-attributes.schema.json")


def adapter_schema() -> Traversable:
    """Path to the JSON Schema of a declarative index adapter."""
    return files(__package__).joinpath("schema", "adapter.schema.json")


def conformance_vectors(name: str) -> Traversable:
    """Path to a conformance vector file (usage score, usage turns, text hash)."""
    return files(__package__).joinpath("conformance", name)


_ID_MATCHERS: Final[tuple[re.Pattern[str], ...]] = tuple(re.compile(p) for p in ID_KEY_PATTERNS)


@lru_cache(maxsize=4096)
def is_id_key(key: str) -> bool:
    """True if the key holds the id of a document in the customer's store (to be pseudonymized)."""
    return any(rx.fullmatch(key) for rx in _ID_MATCHERS)


@lru_cache(maxsize=4096)
def content_kind(key: str) -> ContentKind | None:
    """`drop` if a drop pattern of any dialect matches the key, else `filter`, else `None`."""
    kinds = {kind for rx, kind in _MATCHERS if rx.fullmatch(key)}
    if "drop" in kinds:
        return "drop"
    return "filter" if "filter" in kinds else None


def is_content_key(key: str) -> bool:
    """True if the key carries content in any dialect (`drop` or `filter`)."""
    return content_kind(key) is not None
