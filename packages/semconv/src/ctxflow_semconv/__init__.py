"""ctxflow semantic conventions: C1-C7 constants, JSON Schema and dialect maps."""

import re
from functools import lru_cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Final

from ctxflow_semconv._generated import *  # noqa: F403
from ctxflow_semconv._generated import DIALECTS, GATED_KEYS, ContentKind
from ctxflow_semconv._generated import __all__ as _generated_all

__all__ = [
    *_generated_all,
    "adapter_schema",
    "attributes_schema",
    "conformance_vectors",
    "content_kind",
    "is_content_key",
    "is_gated_key",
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
    """Path to a conformance vector file (config, identity, text hash, ...)."""
    return files(__package__).joinpath("conformance", name)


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


def is_gated_key(key: str) -> bool:
    """True if the registry marks the key `gated` (the consumer decides whether to keep it)."""
    return key in GATED_KEYS
