"""`ctxflow-edge-worker check`: does the core answer, and does it accept the collector's key?

The collector cannot say it: it reports healthy while its exporter drops every batch with a 401,
and its image has no shell to run a probe. This is the probe, for a compose healthcheck or a cron.
It sends the request the collector's exporter sends, to the same URL with the same key, but with
a `text/plain` body. The core checks the key before the content type: a good key gets `415` (and
nothing is ingested nor marked as used), a bad one `401`.
"""

import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass

from ctxflow_edge_worker.config import ConfigError

__all__ = ["CheckResult", "check_core", "run_check"]

_TIMEOUT_S = 5.0
_HTTP_OK = 200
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
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return CheckResult(False, f"core unreachable at {url}: {exc}")
    if status == _HTTP_UNAUTHORIZED:
        return CheckResult(False, f"core rejected the API key (401) at {url}: revoked or wrong")
    if status in (
        _HTTP_OK,
        _HTTP_UNSUPPORTED_MEDIA_TYPE,
    ):  # 415: key accepted, probe body refused on purpose
        return CheckResult(True, f"core accepts the API key at {url}")
    return CheckResult(False, f"core answered {status} at {url}")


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
