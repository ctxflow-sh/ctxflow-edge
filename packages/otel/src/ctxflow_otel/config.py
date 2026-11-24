"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["Config"]

_TRUE = frozenset({"1", "true", "on", "yes"})
# `collector` is the documented value; the others are older spellings of the same thing.
_PASS_THROUGH = frozenset({"collector", "0", "false", "off", "no"})


@dataclass(frozen=True, slots=True)
class Config:
    """ctxflow settings. Standard `OTEL_*` variables are handled by the OpenTelemetry SDK itself.

    Variables:
        CTXFLOW_CUSTODY: `on` (default) or `collector`. With `on`, content never leaves the
            process (see `custody`). With `collector` the SDK leaves the content to a ctxflow
            collector in your network, which strips it there (ADR-006); use it with the edge
            worker route, whose usage analytics needs the text. `off` (and `0`, `false`, `no`)
            still mean `collector`. Any other value raises `ValueError`.
        CTXFLOW_HMAC_KEY: secret for the HMAC-SHA256 that replaces dropped content.
            Without it only lengths are kept.
        CTXFLOW_DETERMINISTIC_IDS: `off` (default) or `on`. When on, the ingestion extras give each
            chunk a deterministic id (uuid5 of source, version, chunker and index; C2).
    """

    custody: bool = True
    hmac_key: str | None = None
    deterministic_ids: bool = False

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
        )
