"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from ctxflow_otel.usage.score import DEFAULT_THRESHOLD

__all__ = ["Config"]

_TRUE = frozenset({"1", "true", "on", "yes"})
_FALSE = frozenset({"0", "false", "off", "no"})
# `collector` is the documented value; the others are older spellings of the same thing.
_PASS_THROUGH = frozenset({"collector", "0", "false", "off", "no"})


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
        CTXFLOW_CUSTODY: `on` (default) or `collector`. With `on`, content never leaves the
            process (see `custody`). With `collector` the SDK leaves the content to a ctxflow
            collector in your network, which strips it there (ADR-006). `off` (and `0`, `false`,
            `no`) still mean `collector`. Any other value raises `ValueError`.
        CTXFLOW_HMAC_KEY: secret of the HMAC-SHA256 that replaces dropped content (else lengths).
        CTXFLOW_DETERMINISTIC_IDS: `on`: deterministic chunk ids in the ingestion extras.
        CTXFLOW_USAGE: `on` (default) or `off`. With custody on, the SDK scores each turn (C5)
            and emits a `ctxflow.usage` span with ids and scores. Any other value raises.
        CTXFLOW_USAGE_THRESHOLD: score in (0, 1] from which an item counts as used (default 0.2).
        CTXFLOW_USAGE_RETRIEVAL_TOOLS: comma-separated names of tools whose result lists retrieved
            items (also: the `ctxflow.retrieval.tool` span attribute).
    """

    custody: bool = True
    hmac_key: str | None = None
    deterministic_ids: bool = False
    usage: bool = True
    usage_threshold: float = DEFAULT_THRESHOLD
    usage_retrieval_tools: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        """Build the config from `env` (default: `os.environ`)."""
        source = os.environ if env is None else env
        raw = source.get("CTXFLOW_CUSTODY", "").strip().lower()
        if raw and raw not in _TRUE and raw not in _PASS_THROUGH:
            raise ValueError(f"CTXFLOW_CUSTODY={raw!r} is not valid: use `on` or `collector`")
        custody = raw not in _PASS_THROUGH
        deterministic = source.get("CTXFLOW_DETERMINISTIC_IDS", "").strip().lower() in _TRUE
        return cls(
            custody=custody,
            hmac_key=source.get("CTXFLOW_HMAC_KEY") or None,
            deterministic_ids=deterministic,
            usage=_usage_flag(source.get("CTXFLOW_USAGE", "")),
            usage_threshold=_threshold(source.get("CTXFLOW_USAGE_THRESHOLD", "")),
            usage_retrieval_tools=frozenset(
                n.strip()
                for n in source.get("CTXFLOW_USAGE_RETRIEVAL_TOOLS", "").split(",")
                if n.strip()
            ),
        )
