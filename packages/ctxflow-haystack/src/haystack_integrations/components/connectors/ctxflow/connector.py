"""`CtxflowConnector`: ctxflow as a Haystack component."""

from __future__ import annotations

from typing import Any

from haystack import component, default_from_dict, default_to_dict
from haystack_integrations.components.connectors.ctxflow.instrumentation import instrument_haystack

__all__ = ["CtxflowConnector"]


@component
class CtxflowConnector:
    """Add ctxflow to a pipeline: creating the component calls `instrument_haystack`.

    It has no inputs and needs no connection:
    `pipeline.add_component("ctxflow", CtxflowConnector())`.
    """

    def __init__(self, content: bool | None = None) -> None:
        """Instrument Haystack; `content` as in `instrument_haystack`."""
        self.content = content
        instrument_haystack(content=content)

    @component.output_types(name=str)
    def run(self) -> dict[str, str]:
        """The name of the connector."""
        return {"name": "ctxflow"}

    def to_dict(self) -> dict[str, Any]:
        """Serialize the component."""
        return default_to_dict(self, content=self.content)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CtxflowConnector:
        """Deserialize the component."""
        return default_from_dict(cls, data)
