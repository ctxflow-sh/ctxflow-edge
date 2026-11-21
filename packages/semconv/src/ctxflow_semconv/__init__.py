"""ctxflow semantic conventions: C1-C7 constants, JSON Schema and dialect maps."""

import re
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Final

from ctxflow_semconv._generated import *  # noqa: F403
from ctxflow_semconv._generated import DIALECTS
from ctxflow_semconv._generated import __all__ as _generated_all

__all__ = [*_generated_all, "attributes_schema", "is_content_key"]


def _compile(pattern: str) -> re.Pattern[str]:
    """Regex of a dialect pattern: `*` is one segment; the key or any sub-key of it matches."""
    segments = ("[^.]+" if seg == "*" else re.escape(seg) for seg in pattern.split("."))
    return re.compile(r"\.".join(segments) + r"(\..+)?")


_CONTENT: Final[tuple[re.Pattern[str], ...]] = tuple(
    _compile(p) for d in DIALECTS for p in d.content_patterns
)


def is_content_key(key: str) -> bool:
    """True if an attribute key carries content in any dialect (see `DIALECTS`)."""
    return any(rx.fullmatch(key) for rx in _CONTENT)


def attributes_schema() -> Traversable:
    """Path to the JSON Schema of a span's `attributes` object."""
    return files(__package__).joinpath("schema", "ctxflow-attributes.schema.json")
