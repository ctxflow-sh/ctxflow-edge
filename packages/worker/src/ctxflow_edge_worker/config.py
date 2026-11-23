"""Typed worker configuration read from the environment (`CTXFLOW_WORKER_*`)."""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["ConfigError", "ObserveConfig", "UsageConfig", "WorkerConfig"]

_MAX_PORT = 65535
_LOG_LEVELS = ("debug", "info", "warning", "error")


class ConfigError(ValueError):
    """A `CTXFLOW_WORKER_*` variable is invalid, or the worker cannot start (bind, SDK init)."""


def _read[T: (int, float)](env: Mapping[str, str], name: str, default: T, kind: type[T]) -> T:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = kind(raw.strip())
    except ValueError:
        raise ConfigError(f"{name}={raw!r} is not a valid {kind.__name__}") from None
    if value <= 0 or not math.isfinite(value):
        raise ConfigError(f"{name} must be a finite number greater than 0")
    return value


def _port(env: Mapping[str, str], name: str) -> int:
    port = _read(env, name, 4319, int)
    if port > _MAX_PORT:
        raise ConfigError(f"{name} must be at most {_MAX_PORT}")
    return port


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
    settle_s: float = 8.0
    idle_timeout_s: float = 30.0
    buffer_ttl_s: float = 300.0
    buffer_max_traces: int = 1000
    buffer_max_bytes: int = 64 * 1024 * 1024
    buffer_max_trace_bytes: int = 8 * 1024 * 1024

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
            port=_port(e, p + "PORT"),
            max_body_bytes=_read(e, p + "MAX_BODY_BYTES", 16 * 1024 * 1024, int),
            threshold=threshold,
            settle_s=_read(e, p + "SETTLE_S", 8.0, float),
            idle_timeout_s=_read(e, p + "IDLE_TIMEOUT_S", 30.0, float),
            buffer_ttl_s=_read(e, p + "BUFFER_TTL_S", 300.0, float),
            buffer_max_traces=_read(e, p + "BUFFER_MAX_TRACES", 1000, int),
            buffer_max_bytes=_read(e, p + "BUFFER_MAX_BYTES", 64 * 1024 * 1024, int),
            buffer_max_trace_bytes=_read(e, p + "BUFFER_MAX_TRACE_BYTES", 8 * 1024 * 1024, int),
        )


@dataclass(frozen=True, slots=True)
class ObserveConfig:
    """Settings of the `observe` subcommands (`CTXFLOW_WORKER_OBSERVE_*`).

    Variables:
        CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR: directory of adapter files (local mode, no signature).
        CTXFLOW_WORKER_OBSERVE_STATE_PATH: SQLite state file (default `observe-state.sqlite`).
            Put it on a volume: if it is lost the observer takes a new baseline (`resync`).
        CTXFLOW_WORKER_OBSERVE_INTERVAL_S: seconds between polls (default 60).
        CTXFLOW_WORKER_OBSERVE_DSN_<CONNECTION>: DSN of the connection an adapter names, e.g.
            `connection: spike_unst` reads `CTXFLOW_WORKER_OBSERVE_DSN_SPIKE_UNST`. Use a
            read-only role.
        CTXFLOW_WORKER_OBSERVE_SOURCE_<CONNECTION>: root of the source a `kind: source` adapter
            names: a directory (`backend: dir`) or a bucket name (`backend: s3`). S3 credentials
            and endpoint come from the standard AWS variables or credential chain, never from here.
    """

    adapters_dir: Path
    state_path: Path = Path("observe-state.sqlite")
    interval_s: float = 60.0
    dsns: Mapping[str, str] = field(default_factory=dict)
    sources: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ObserveConfig":
        """Build the config from `env` (default: `os.environ`)."""
        e = os.environ if env is None else env
        p = "CTXFLOW_WORKER_OBSERVE_"
        adapters_dir = e.get(p + "ADAPTERS_DIR", "").strip()
        if not adapters_dir:
            raise ConfigError(f"{p}ADAPTERS_DIR is required")
        dsn_prefix = p + "DSN_"
        source_prefix = p + "SOURCE_"
        return cls(
            adapters_dir=Path(adapters_dir),
            state_path=Path(e.get(p + "STATE_PATH", "").strip() or "observe-state.sqlite"),
            interval_s=_read(e, p + "INTERVAL_S", 60.0, float),
            dsns={
                name[len(dsn_prefix) :].lower(): value.strip()
                for name, value in e.items()
                if name.startswith(dsn_prefix) and value.strip()
            },
            sources={
                name[len(source_prefix) :].lower(): value.strip()
                for name, value in e.items()
                if name.startswith(source_prefix) and value.strip()
            },
        )

    def dsn(self, connection: str) -> str:
        """DSN of a named connection. Raises `ConfigError` naming the variable that is missing."""
        try:
            return self.dsns[connection]
        except KeyError:
            raise ConfigError(
                f"connection {connection!r} has no DSN: set "
                f"CTXFLOW_WORKER_OBSERVE_DSN_{connection.upper()}"
            ) from None

    def source_root(self, connection: str) -> str:
        """Root (directory or bucket) of a named connection. Raises `ConfigError` if unset."""
        try:
            return self.sources[connection]
        except KeyError:
            raise ConfigError(
                f"connection {connection!r} has no root: set "
                f"CTXFLOW_WORKER_OBSERVE_SOURCE_{connection.upper()}"
            ) from None
