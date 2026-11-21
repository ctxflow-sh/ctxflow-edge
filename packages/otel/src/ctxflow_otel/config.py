"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["Config"]

_FALSE = frozenset({"0", "false", "off", "no"})


@dataclass(frozen=True, slots=True)
class Config:
    """ctxflow settings. Standard `OTEL_*` variables are handled by the OpenTelemetry SDK itself.

    Variables:
        CTXFLOW_CUSTODY: `on` (default) or `off`. When on, content never leaves
            the process (see `custody`).
        CTXFLOW_HMAC_KEY: secret for the HMAC-SHA256 that replaces dropped content.
            Without it only lengths are kept.
    """

    custody: bool = True
    hmac_key: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        """Build the config from `env` (default: `os.environ`)."""
        source = os.environ if env is None else env
        custody = source.get("CTXFLOW_CUSTODY", "on").strip().lower() not in _FALSE
        return cls(custody=custody, hmac_key=source.get("CTXFLOW_HMAC_KEY") or None)
