"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from ctxflow_otel.usage.score import DEFAULT_THRESHOLD

__all__ = ["Config", "ignored_custody_variables"]

# Variables of the custody feature (removed, ADR-016): ignored, with a warning.
_REMOVED: Final = ("CTXFLOW_CUSTODY", "CTXFLOW_HMAC_KEY")
_TRUE = frozenset({"1", "true", "on", "yes"})
_FALSE = frozenset({"0", "false", "off", "no"})


def ignored_custody_variables(env: Mapping[str, str] | None = None) -> list[str]:
    """The removed custody variables (`CTXFLOW_CUSTODY`, `CTXFLOW_HMAC_KEY`) that are still set."""
    source = os.environ if env is None else env
    return [name for name in _REMOVED if source.get(name)]


def _usage_flag(raw: str) -> bool:
    value = raw.strip().lower()
    if value and value not in _TRUE and value not in _FALSE:
        raise ValueError(f"CTXFLOW_USAGE={value!r} is not valid: use `on` or `off`")
    return value not in _FALSE


def _threshold(raw: str) -> float:
    if not raw.strip():
        return DEFAULT_THRESHOLD
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if not 0 < value <= 1:
        raise ValueError(
            f"CTXFLOW_USAGE_THRESHOLD={raw.strip()!r} is not valid: use a number in (0, 1]"
        )
    return value


@dataclass(frozen=True, slots=True)
class Config:
    """ctxflow settings. Standard `OTEL_*` variables are handled by the OpenTelemetry SDK itself.

    Variables:
        CTXFLOW_DETERMINISTIC_IDS: `on`: deterministic chunk ids in the ingestion extras.
        CTXFLOW_USAGE: `on` (default) or `off`: the SDK scores each turn (C5, a `ctxflow.usage`
            span). Invalid values raise `ValueError`.
        CTXFLOW_USAGE_THRESHOLD: score in (0, 1] from which an item counts as used (default 0.2).
        CTXFLOW_USAGE_RETRIEVAL_TOOLS: comma-separated names of tools whose result lists retrieved
            items (also: the `ctxflow.retrieval.tool` span attribute).
    """

    deterministic_ids: bool = False
    usage: bool = True
    usage_threshold: float = DEFAULT_THRESHOLD
    usage_retrieval_tools: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        """Build the config from `env` (default: `os.environ`)."""
        source = os.environ if env is None else env
        deterministic = source.get("CTXFLOW_DETERMINISTIC_IDS", "").strip().lower() in _TRUE
        return cls(
            deterministic_ids=deterministic,
            usage=_usage_flag(source.get("CTXFLOW_USAGE", "")),
            usage_threshold=_threshold(source.get("CTXFLOW_USAGE_THRESHOLD", "")),
            usage_retrieval_tools=frozenset(
                n.strip()
                for n in source.get("CTXFLOW_USAGE_RETRIEVAL_TOOLS", "").split(",")
                if n.strip()
            ),
        )
