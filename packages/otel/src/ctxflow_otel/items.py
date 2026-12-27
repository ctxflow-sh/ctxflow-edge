"""The item attributes of a retrieval, for the integrations that make their own spans."""

from collections.abc import Sequence

from opentelemetry.util.types import AttributeValue

from ctxflow_otel.selection import kept_attributes, read_items

__all__ = ["item_attributes"]


def item_attributes(items: Sequence[object]) -> dict[str, AttributeValue]:
    """The `ctxflow.retrieval.item_*` attributes of the returned `items` (objects or mappings with
    `id`, `content`, `score` and `metadata`): ids, text hashes, scores and source keys, no text."""
    described = read_items(items)
    return {} if described is None else kept_attributes(described)
