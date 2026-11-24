"""`ctxflow-edge-worker check`: does the core answer, and does it accept the collector's key?

The collector cannot say it: it reports healthy while its exporter drops every batch with a 401,
and its image has no shell to run a probe. This is the probe, for a compose healthcheck or a cron.
It sends the request the collector's exporter sends, to the same URL with the same key, but with
a `text/plain` body. The core checks the key before the content type: a good key gets `415` with the
core's OTLP error body (and nothing is ingested nor marked as used), a bad one `401`.
"""

import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass

from ctxflow_edge_worker.config import ConfigError

__all__ = ["CheckResult", "check_core", "run_check"]

_TIMEOUT_S = 5.0
_BODY_LIMIT = 4096
_RPC_INVALID_ARGUMENT = 3  # google.rpc.Code in the core's OTLP error bodies
_HTTP_UNAUTHORIZED = 401
_HTTP_UNSUPPORTED_MEDIA_TYPE = 415


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of the probe: `ok` and one line that says what is wrong (or that it is fine)."""

    ok: bool
    message: str


def check_core(endpoint: str, api_key: str, timeout_s: float = _TIMEOUT_S) -> CheckResult:
    """Probe `endpoint` (the base URL the collector exports to) with `api_key`."""
    url = endpoint.rstrip("/") + "/v1/traces"
    request = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={"Content-Type": "text/plain", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status, body = response.status, response.read(_BODY_LIMIT)
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read(_BODY_LIMIT)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        return CheckResult(False, f"core unreachable at {url}: {exc}")
    if status == _HTTP_UNAUTHORIZED:
        return CheckResult(False, f"core rejected the API key (401) at {url}: revoked or wrong")
    if status == _HTTP_UNSUPPORTED_MEDIA_TYPE and _is_core_body(body):
        return CheckResult(True, f"core accepts the API key at {url}")
    # 200 is no proof either: the core never answers 200 to this probe, so something else does.
    return CheckResult(
        False,
        f"unexpected answer {status} at {url}: the endpoint may not be the ctxflow core "
        "(a proxy or another service)",
    )


def _is_core_body(body: bytes) -> bool:
    """True for the core's error body for an unsupported content type: `{"code":3,...}`."""
    try:
        parsed: object = json.loads(body)
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("code") == _RPC_INVALID_ARGUMENT


def run_check(env: Mapping[str, str] | None = None) -> int:
    """Read `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`, print one line, return 0 or 1."""
    source = os.environ if env is None else env
    endpoint = source.get("CTXFLOW_CORE_ENDPOINT", "").strip()
    key = source.get("CTXFLOW_API_KEY", "").strip()
    if not endpoint or not key:
        raise ConfigError("check needs CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY")
    result = check_core(endpoint, key)
    print(("ok: " if result.ok else "FAIL: ") + result.message)
    return 0 if result.ok else 1
