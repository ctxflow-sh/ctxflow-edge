"""What a provider module receives and returns, independent of the HTTP server."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from ctxflow_e2e.jsonutil import JsonObject, JsonValue


@dataclass(frozen=True)
class Request:
    """One request, with the path relative to the provider root (`/chat/completions`)."""

    method: str
    path: str
    body: JsonObject = field(default_factory=dict)


@dataclass(frozen=True)
class Reply:
    """A JSON answer (`body`) or, when `events` is set, a server-sent event stream.

    Each event is `(name, data)`; a `None` name writes only the `data:` line.
    """

    status: int = 200
    body: JsonValue = None
    events: tuple[tuple[str | None, str], ...] | None = None


class Provider(Protocol):
    """One provider API (OpenAI, later others) answering from the scenario script."""

    def handle(self, request: Request, script: Mapping[str, JsonValue]) -> Reply:
        """Answer `request` with the canned answers of `script` (model name -> answer)."""
        ...
