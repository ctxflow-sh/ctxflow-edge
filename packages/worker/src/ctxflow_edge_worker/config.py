"""Typed worker configuration read from the environment (`CTXFLOW_WORKER_*`)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["ConfigError", "WorkerConfig"]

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
