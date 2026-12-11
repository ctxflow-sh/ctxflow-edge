"""ctxflow semantic conventions: C1-C9 constants, JSON Schema and key lists."""

from importlib.resources import files
from importlib.resources.abc import Traversable

from ctxflow_semconv._generated import *  # noqa: F403
from ctxflow_semconv._generated import GATED_KEYS
from ctxflow_semconv._generated import __all__ as _generated_all

__all__ = [
    *_generated_all,
    "adapter_schema",
    "attributes_schema",
    "conformance_vectors",
    "is_gated_key",
]


def attributes_schema() -> Traversable:
    """Path to the JSON Schema of a span's `attributes` object."""
    return files(__package__).joinpath("schema", "ctxflow-attributes.schema.json")


def adapter_schema() -> Traversable:
    """Deprecated: path to the JSON Schema of a retired index adapter, kept for older adapters."""
    return files(__package__).joinpath("schema", "adapter.schema.json")


def conformance_vectors(name: str) -> Traversable:
    """Path to a conformance vector file (config, identity, text hash, ...)."""
    return files(__package__).joinpath("conformance", name)


def is_gated_key(key: str) -> bool:
    """True if the registry marks the key `gated` (the consumer decides whether to keep it)."""
    return key in GATED_KEYS
