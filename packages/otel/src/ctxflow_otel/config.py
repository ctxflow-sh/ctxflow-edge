"""Typed configuration read from the environment (`CTXFLOW_*`; `OTEL_*` is read by the SDK)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from ctxflow_semconv import CustodyMode

from ctxflow_otel.text import Hashing
from ctxflow_otel.usage.score import DEFAULT_THRESHOLD

__all__ = ["Config", "CustodyMode", "custody_mode"]

_TRUE = frozenset({"1", "true", "on", "yes"})
_FALSE = frozenset({"0", "false", "off", "no"})


def custody_mode(raw: str) -> CustodyMode:
    """`CTXFLOW_CUSTODY` as a mode: empty or `off` (also `0`, `false`, `no`) is `off`, the default;
    `on` (also `1`, `true`, `yes`); `collector`. Any other value raises `ValueError`.
    """
    value = raw.strip().lower()
    if not value or value in _FALSE:
        return CustodyMode.OFF
    if value in _TRUE:
        return CustodyMode.ON
    if value == CustodyMode.COLLECTOR:
        return CustodyMode.COLLECTOR
    raise ValueError(f"CTXFLOW_CUSTODY={value!r} is not valid: use `off`, `on` or `collector`")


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
        CTXFLOW_CUSTODY: `off` (default), `on` or `collector` (ADR-014). With `off` the content
            (prompts, answers, chunk text, tool results, exceptions) is exported as it is, chunk
            ids leave as stored and text hashes are plain sha256 (HMAC when a key is set). With
            `on` content never leaves the process (see `custody`): ids and hashes are HMAC under
            the key, which is then required. With `collector` the SDK leaves the content to a
            ctxflow collector in your network running the custody config, which strips it there
            (ADR-006). Any other value raises `ValueError`.
        CTXFLOW_HMAC_KEY: secret of the HMAC-SHA256 of ids and hashes. Required with custody;
            optional with `off`, where it keys the text hashes (not the ids).
        CTXFLOW_DETERMINISTIC_IDS: `on`: deterministic chunk ids in the ingestion extras.
        CTXFLOW_USAGE: `on` (default) or `off`. With custody `off` or `on`, the SDK scores each
            turn (C5) and emits a `ctxflow.usage` span with ids and scores (with `collector` the
            collector scores). Any other value raises.
        CTXFLOW_USAGE_THRESHOLD: score in (0, 1] from which an item counts as used (default 0.2).
        CTXFLOW_USAGE_RETRIEVAL_TOOLS: comma-separated names of tools whose result lists retrieved
            items (also: the `ctxflow.retrieval.tool` span attribute).
    """

    custody: CustodyMode = CustodyMode.OFF
    hmac_key: str | None = None
    deterministic_ids: bool = False
    usage: bool = True
    usage_threshold: float = DEFAULT_THRESHOLD
    usage_retrieval_tools: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        """Build the config from `env` (default: `os.environ`)."""
        source = os.environ if env is None else env
        custody = custody_mode(source.get("CTXFLOW_CUSTODY", ""))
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

    def hashing(self, mode: CustodyMode | None = None) -> Hashing:
        """The id and hash rule of `mode` (default: this config's mode) with this config's key."""
        key = self.hmac_key.encode("utf-8") if self.hmac_key else None
        return Hashing(key, (mode or self.custody) is not CustodyMode.OFF)
