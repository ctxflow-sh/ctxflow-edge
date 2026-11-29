"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

__all__ = ["Config", "ignored_custody_variables", "ignored_usage_variables"]

# Variables of the custody feature (removed, ADR-016): ignored, with a warning.
_REMOVED: Final = ("CTXFLOW_CUSTODY", "CTXFLOW_HMAC_KEY")
# Variables of the usage judgement (removed in 0.3): ignored, with a warning.
_REMOVED_USAGE: Final = (
    "CTXFLOW_USAGE",
    "CTXFLOW_USAGE_THRESHOLD",
    "CTXFLOW_USAGE_RETRIEVAL_TOOLS",
)
_TRUE = frozenset({"1", "true", "on", "yes"})


def ignored_custody_variables(env: Mapping[str, str] | None = None) -> list[str]:
    """The removed custody variables (`CTXFLOW_CUSTODY`, `CTXFLOW_HMAC_KEY`) that are still set."""
    source = os.environ if env is None else env
    return [name for name in _REMOVED if source.get(name)]


def ignored_usage_variables(env: Mapping[str, str] | None = None) -> list[str]:
    """The removed `CTXFLOW_USAGE*` variables that are still set (they have no effect since 0.3)."""
    source = os.environ if env is None else env
    return [name for name in _REMOVED_USAGE if source.get(name)]


@dataclass(frozen=True, slots=True)
class Config:
    """ctxflow settings. Standard `OTEL_*` variables are handled by the OpenTelemetry SDK itself.

    Variables:
        CTXFLOW_DETERMINISTIC_IDS: `on`: deterministic chunk ids in the ingestion extras.
    """

    deterministic_ids: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        """Build the config from `env` (default: `os.environ`)."""
        source = os.environ if env is None else env
        deterministic = source.get("CTXFLOW_DETERMINISTIC_IDS", "").strip().lower() in _TRUE
        return cls(
            deterministic_ids=deterministic,
        )
