"""ctxflow semantic conventions: C1-C7 constants, JSON Schema and dialect maps."""

from importlib.resources import files
from importlib.resources.abc import Traversable

from ctxflow_semconv._generated import *  # noqa: F403
from ctxflow_semconv._generated import __all__ as _generated_all

__all__ = [*_generated_all, "attributes_schema"]


def attributes_schema() -> Traversable:
    """Path to the JSON Schema of a span's `attributes` object."""
    return files(__package__).joinpath("schema", "ctxflow-attributes.schema.json")
