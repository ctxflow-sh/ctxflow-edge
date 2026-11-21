"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["Config"]

_FALSE = frozenset({"0", "false", "off", "no"})
_TRUE = frozenset({"1", "true", "on", "yes"})


@dataclass(frozen=True, slots=True)
class Config:
    """ctxflow settings. Standard `OTEL_*` variables are handled by the OpenTelemetry SDK itself.

    Variables:
        CTXFLOW_CUSTODY: `on` (default) or `off`. When on, content never leaves
            the process (see `custody`).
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
        custody = source.get("CTXFLOW_CUSTODY", "on").strip().lower() not in _FALSE
        deterministic = source.get("CTXFLOW_DETERMINISTIC_IDS", "").strip().lower() in _TRUE
        return cls(
            custody=custody,
            hmac_key=source.get("CTXFLOW_HMAC_KEY") or None,
            deterministic_ids=deterministic,
        )
