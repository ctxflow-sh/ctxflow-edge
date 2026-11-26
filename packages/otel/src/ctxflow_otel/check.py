"""`ctxflow-otel check`: is this process set up to send to ctxflow?

One line per check (`ok:`, `warn:` or `FAIL:`), exit code 1 if any check failed:

- config: the `CTXFLOW_*` variables parse (`Config.from_env`, the same rules as `init()`).
- custody and key: `on` and `collector` need `CTXFLOW_HMAC_KEY` (ADR-014); the key id is printed so
  you can compare it between ingestion, agent and collector hosts; `collector` while the exporter
  sends to ctxflow itself is reported (the SDK then applies `on`).
- exporter: the OTLP/HTTP traces endpoint the SDK exports to (`OTEL_EXPORTER_OTLP_*`), with its
  headers. The ctxflow core is recognized and must accept the API key; anything else that answers
  (your collector) only counts as reachable.
- core: with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` (the collector's settings), the core
  must answer and accept that key. Use it where the collector runs: the collector reports healthy
  while its exporter drops every batch with a 401.

The probe is the request an OTLP exporter sends, to the same URL with the same headers, but with a
`text/plain` body. The core checks the key before the content type: a good key gets `415` with the
core's OTLP error body (nothing is ingested), a bad one `401`.
"""

import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from ctxflow_semconv import CustodyMode
from opentelemetry.util.re import parse_env_headers

from ctxflow_otel.config import Config
from ctxflow_otel.guard import targets_ctxflow
from ctxflow_otel.text import key_id

__all__ = ["Level", "Probe", "Result", "probe", "run_check", "traces_target"]

_TIMEOUT_S: Final = 5.0
_BODY_LIMIT: Final = 4096
_TRACES_PATH: Final = "v1/traces"
_DEFAULT_ENDPOINT: Final = "http://localhost:4318/"
_RPC_INVALID_ARGUMENT: Final = 3  # google.rpc.Code in the core's OTLP error bodies
_HTTP_UNAUTHORIZED: Final = 401
_HTTP_UNSUPPORTED_MEDIA_TYPE: Final = 415
_MIN_KEY_BYTES: Final = 32


class Level(StrEnum):
    """Outcome of one check."""

    OK = "ok"
    WARN = "warn"
    FAIL = "FAIL"


@dataclass(frozen=True, slots=True)
class Result:
    """One check: its level and one line that says what is wrong (or that it is fine)."""

    level: Level
    message: str


@dataclass(frozen=True, slots=True)
class Probe:
    """What an OTLP/HTTP endpoint answered to the probe: `status` is None if it is unreachable."""

    url: str
    status: int | None
    is_core: bool
    error: str = ""


def traces_target(env: Mapping[str, str]) -> tuple[str, Mapping[str, str]]:
    """The traces URL and headers the OTLP/HTTP exporter uses with `env` (spec rules).

    `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is used as it is; `OTEL_EXPORTER_OTLP_ENDPOINT` gets
    `/v1/traces` appended; the default is `http://localhost:4318/v1/traces`. Signal headers win over
    the generic ones.
    """
    url = env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if not url:
        base = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip() or _DEFAULT_ENDPOINT
        url = base if base.endswith("/") else base + "/"
        url += _TRACES_PATH
    raw = env.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or env.get("OTEL_EXPORTER_OTLP_HEADERS", "")
    return url, parse_env_headers(raw, liberal=True)


def probe(url: str, headers: Mapping[str, str], timeout_s: float = _TIMEOUT_S) -> Probe:
    """POST a `text/plain` body to `url` with `headers`; nothing is ingested anywhere."""
    request = urllib.request.Request(
        url, data=b"{}", method="POST", headers={**headers, "Content-Type": "text/plain"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status, body = response.status, response.read(_BODY_LIMIT)
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read(_BODY_LIMIT)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        return Probe(url, None, False, str(exc))
    is_core = status == _HTTP_UNSUPPORTED_MEDIA_TYPE and _is_core_body(body)
    return Probe(url, status, is_core)


def _is_core_body(body: bytes) -> bool:
    """True for the core's error body for an unsupported content type: `{"code":3,...}`."""
    try:
        parsed: object = json.loads(body)
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("code") == _RPC_INVALID_ARGUMENT


def _custody(config: Config, url: str, headers: Mapping[str, str]) -> list[Result]:
    mode = config.custody
    results: list[Result] = []
    if config.hmac_key:
        kid = key_id(config.hmac_key.encode("utf-8"))
        results.append(
            Result(
                Level.OK,
                f"CTXFLOW_HMAC_KEY set, key id {kid}: it must be the same on every ingestion, "
                "agent and collector host",
            )
        )
        if len(config.hmac_key.encode("utf-8")) < _MIN_KEY_BYTES:
            results.append(
                Result(
                    Level.WARN, "CTXFLOW_HMAC_KEY is shorter than 32 bytes: openssl rand -hex 32"
                )
            )
    elif mode is CustodyMode.OFF:
        results.append(
            Result(Level.OK, "custody off without a key: ids as stored, plain sha256 hashes")
        )
    else:
        results.append(
            Result(
                Level.FAIL,
                f"CTXFLOW_CUSTODY={mode.value} needs CTXFLOW_HMAC_KEY: without it no chunk ids, "
                "hashes or usage per chunk leave the SDK",
            )
        )
    if mode is CustodyMode.COLLECTOR and targets_ctxflow(url, " ".join(headers.values())):
        results.append(
            Result(
                Level.WARN,
                f"CTXFLOW_CUSTODY=collector but the exporter sends to ctxflow itself ({url}): "
                "the SDK applies `on`. Point it at your ctxflow collector",
            )
        )
    return results


def _exporter(env: Mapping[str, str], url: str, headers: Mapping[str, str]) -> Result:
    exporter = env.get("OTEL_TRACES_EXPORTER", "").strip().lower() or "otlp_proto_http"
    if exporter != "otlp_proto_http":
        return Result(Level.WARN, f"OTEL_TRACES_EXPORTER={exporter}: the endpoint is not probed")
    found = probe(url, headers)
    if found.status is None:
        return Result(Level.FAIL, f"exporter endpoint unreachable at {url}: {found.error}")
    if found.status == _HTTP_UNAUTHORIZED:
        return Result(Level.FAIL, f"core rejected the API key (401) at {url}: revoked or wrong")
    if found.is_core:
        return Result(Level.OK, f"exporter sends to the ctxflow core at {url}, key accepted")
    return Result(
        Level.OK,
        f"exporter endpoint reachable at {url} (HTTP {found.status}, not the ctxflow core: "
        "your collector, which holds the API key)",
    )


def _core(endpoint: str, api_key: str) -> Result:
    url = endpoint.rstrip("/") + "/" + _TRACES_PATH
    found = probe(url, {"Authorization": f"Bearer {api_key}"})
    if found.status is None:
        return Result(Level.FAIL, f"core unreachable at {url}: {found.error}")
    if found.status == _HTTP_UNAUTHORIZED:
        return Result(Level.FAIL, f"core rejected CTXFLOW_API_KEY (401) at {url}: revoked or wrong")
    if found.is_core:
        return Result(Level.OK, f"core accepts CTXFLOW_API_KEY at {url}")
    # 200 is no proof either: the core never answers 200 to this probe, so something else does.
    return Result(
        Level.FAIL,
        f"unexpected answer {found.status} at {url}: CTXFLOW_CORE_ENDPOINT may not be the "
        "ctxflow core (a proxy or another service)",
    )


def run_check(env: Mapping[str, str] | None = None) -> int:
    """Run every check, print one line each, return 0 if none failed, else 1."""
    source = os.environ if env is None else env
    results: list[Result] = []
    url, headers = traces_target(source)
    try:
        config = Config.from_env(source)
    except ValueError as exc:
        results.append(Result(Level.FAIL, f"config: {exc}"))
    else:
        usage = "on" if config.usage else "off"
        results.append(
            Result(Level.OK, f"config: CTXFLOW_CUSTODY={config.custody.value}, usage {usage}")
        )
        results.extend(_custody(config, url, headers))
    results.append(_exporter(source, url, headers))
    endpoint = source.get("CTXFLOW_CORE_ENDPOINT", "").strip()
    api_key = source.get("CTXFLOW_API_KEY", "").strip()
    if endpoint and api_key:
        results.append(_core(endpoint, api_key))
    elif endpoint or api_key:
        results.append(
            Result(Level.FAIL, "set both CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY, or neither")
        )
    for result in results:
        print(f"{result.level.value}: {result.message}")
    return 1 if any(r.level is Level.FAIL for r in results) else 0
