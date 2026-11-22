"""Typed worker configuration read from the environment (`CTXFLOW_WORKER_*`)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["ConfigError", "UsageConfig", "WorkerConfig"]

_LOG_LEVELS = ("debug", "info", "warning", "error")


class ConfigError(ValueError):
    """A `CTXFLOW_WORKER_*` variable is missing or has an invalid value."""


def _read[T: (int, float)](env: Mapping[str, str], name: str, default: T, kind: type[T]) -> T:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = kind(raw.strip())
    except ValueError:
        raise ConfigError(f"{name}={raw!r} is not a valid {kind.__name__}") from None
    if value <= 0:
        raise ConfigError(f"{name} must be greater than 0")
    return value


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    """Settings shared by every subcommand.

    Variables:
        CTXFLOW_WORKER_LOG_LEVEL: `debug`, `info` (default), `warning` or `error`.
        CTXFLOW_WORKER_STATS_INTERVAL_S: seconds between stats log lines (default 30).
    """

    log_level: str = "info"
    stats_interval_s: float = 30.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WorkerConfig":
        """Build the config from `env` (default: `os.environ`)."""
        source = os.environ if env is None else env
        level = source.get("CTXFLOW_WORKER_LOG_LEVEL", "info").strip().lower()
        if level not in _LOG_LEVELS:
            raise ConfigError(f"CTXFLOW_WORKER_LOG_LEVEL must be one of {', '.join(_LOG_LEVELS)}")
        return cls(
            log_level=level,
            stats_interval_s=_read(source, "CTXFLOW_WORKER_STATS_INTERVAL_S", 30.0, float),
        )


@dataclass(frozen=True, slots=True)
class UsageConfig:
    """Settings of the `usage` subcommand (`CTXFLOW_WORKER_USAGE_*`; see the README table)."""

    host: str = "127.0.0.1"
    port: int = 4319
    max_body_bytes: int = 16 * 1024 * 1024
    threshold: float = 0.2
    settle_s: float = 2.0
    idle_timeout_s: float = 30.0
    buffer_ttl_s: float = 300.0
    buffer_max_traces: int = 1000
    buffer_max_bytes: int = 64 * 1024 * 1024

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "UsageConfig":
        """Build the config from `env` (default: `os.environ`)."""
        e = os.environ if env is None else env
        p = "CTXFLOW_WORKER_USAGE_"
        threshold = _read(e, p + "THRESHOLD", 0.2, float)
        if threshold > 1:
            raise ConfigError(f"{p}THRESHOLD must be at most 1")
        return cls(
            host=e.get(p + "HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_read(e, p + "PORT", 4319, int),
            max_body_bytes=_read(e, p + "MAX_BODY_BYTES", 16 * 1024 * 1024, int),
            threshold=threshold,
            settle_s=_read(e, p + "SETTLE_S", 2.0, float),
            idle_timeout_s=_read(e, p + "IDLE_TIMEOUT_S", 30.0, float),
            buffer_ttl_s=_read(e, p + "BUFFER_TTL_S", 300.0, float),
            buffer_max_traces=_read(e, p + "BUFFER_MAX_TRACES", 1000, int),
            buffer_max_bytes=_read(e, p + "BUFFER_MAX_BYTES", 64 * 1024 * 1024, int),
        )
