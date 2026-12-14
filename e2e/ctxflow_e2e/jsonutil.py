"""Typed access to parsed JSON: narrow a value or raise, so no code needs `Any` or a cast."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject = dict[str, JsonValue]


def parse(raw: str | bytes) -> JsonValue:
    """Parse JSON text."""
    value: JsonValue = json.loads(raw)
    return value


def obj(value: object, what: str = "value") -> JsonObject:
    """`value` as a JSON object, or a TypeError naming `what`."""
    if not isinstance(value, dict):
        raise TypeError(f"{what} must be an object, got {type(value).__name__}")
    return {str(k): v for k, v in value.items()}


def arr(value: object, what: str = "value") -> list[JsonValue]:
    """`value` as a JSON array, or a TypeError naming `what`."""
    if not isinstance(value, list):
        raise TypeError(f"{what} must be an array, got {type(value).__name__}")
    return list(value)


def text(value: object, what: str = "value") -> str:
    """`value` as a string, or a TypeError naming `what`."""
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a string, got {type(value).__name__}")
    return value


def integer(value: object, what: str = "value") -> int:
    """`value` as an integer (not a bool), or a TypeError naming `what`."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an integer, got {type(value).__name__}")
    return value


def get(source: Mapping[str, JsonValue], path: Sequence[str]) -> JsonValue:
    """The value at `path` of nested objects, or None when a step is missing."""
    current: JsonValue = dict(source)
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current
