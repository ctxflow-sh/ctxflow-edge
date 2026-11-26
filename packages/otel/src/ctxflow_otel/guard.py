"""Fail-closed guard for `CTXFLOW_CUSTODY=collector` (ADR-006, still valid in custody mode).

In that mode the SDK leaves content to a collector in the customer's network, which runs the
custody config. If the exporter in fact sends to ctxflow itself (a ctxflow key in the headers, or a
`*.ctxflow.sh` host), content would reach the SaaS although the customer chose custody: custody
then stays on in the SDK (the mode it declares is `on`) and an error is logged. The default mode,
`off` (ADR-014), sends content on purpose and has no guard.
"""

import ipaddress
import logging
import os
from collections.abc import Mapping
from typing import Final
from urllib.parse import unquote, urlparse

from opentelemetry.sdk.trace.export import SpanExporter

__all__ = ["keep_custody", "targets_ctxflow"]

_log = logging.getLogger(__name__)
_SAAS_DOMAIN: Final = "ctxflow.sh"
_ENDPOINT_VARS: Final = ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT")
_HEADER_VARS: Final = ("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS")


def _is_saas(host: str) -> bool:
    host = host.lower().rstrip(".")  # `app.ctxflow.sh.` is the same name
    return host == _SAAS_DOMAIN or host.endswith("." + _SAAS_DOMAIN)


def _is_private(host: str) -> bool:
    """Loopback, private or link-local address, `localhost`, or a bare name (a compose service)."""
    host = host.rstrip(".")
    if host == "localhost" or ("." not in host and ":" not in host):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def _header_text(headers: object) -> str:
    """Header values as one string: a dict, a sequence of pairs or the `k=v,k2=v2` form."""
    if isinstance(headers, str):
        return unquote(headers)
    if isinstance(headers, Mapping):
        return " ".join(str(v) for v in headers.values())
    if isinstance(headers, list | tuple):
        return " ".join(str(p[-1]) for p in headers if isinstance(p, tuple | list) and p)
    return ""


def _effective(exporter: SpanExporter) -> tuple[str, str] | None:
    """`(endpoint, header values)` the exporter will use (env and args merged), or None.

    Reads private attributes of the pinned SDK (1.45): HTTP `_endpoint` and `_client._headers`, gRPC
    `_endpoint` and `_headers`. An exporter that shows no endpoint is not inspectable.
    """
    client = getattr(exporter, "_client", None)
    endpoint = getattr(exporter, "_endpoint", None) or getattr(client, "_endpoint", None)
    if not isinstance(endpoint, str) or not endpoint:
        return None
    headers = getattr(client, "_headers", None) or getattr(exporter, "_headers", None)
    return endpoint, _header_text(headers)


def _from_env(env: Mapping[str, str]) -> tuple[str, str]:
    endpoint = next((env[n] for n in _ENDPOINT_VARS if env.get(n)), "")
    return endpoint, " ".join(unquote(env.get(n, "")) for n in _HEADER_VARS)


def _host(endpoint: str) -> str:
    """The lowercase host of `endpoint`; `""` when there is none or the URL does not parse (its
    text is never echoed: it can hold credentials)."""
    try:
        return (urlparse(endpoint).hostname or "").lower() if endpoint else ""
    except ValueError:
        return ""


def targets_ctxflow(endpoint: str, headers: str) -> bool:
    """True if an exporter with this endpoint and these header values sends to ctxflow itself:
    a ctxflow API key (`Bearer ctx_...`) in the headers, or a `*.ctxflow.sh` host."""
    host = _host(endpoint)
    return "bearer ctx_" in headers.lower() or _is_saas(host)


def keep_custody(exporter: SpanExporter, env: Mapping[str, str] | None = None) -> bool:
    """True when the SDK must strip content although `CTXFLOW_CUSTODY=collector` is set.

    Looks at the exporter instance first (its resolved endpoint and headers), at the env variables
    only when it exposes none. Logs once per exporter: an ERROR (and True) when it carries a
    ctxflow key or points at ctxflow's SaaS; a WARNING for a public non-ctxflow host (a public
    collector is legitimate, but nobody checks it); a reminder otherwise.
    """
    inspected = _effective(exporter)
    endpoint, headers = (
        inspected if inspected is not None else _from_env(os.environ if env is None else env)
    )
    host = _host(endpoint)
    has_key = "bearer ctx_" in headers.lower()
    if targets_ctxflow(endpoint, headers):
        _log.error(
            "CTXFLOW_CUSTODY=collector ignored: this exporter sends to ctxflow itself (%s). "
            "Content is still removed by the SDK. Point the app at your own ctxflow collector, "
            "which holds the key and strips content (custody config), or set CTXFLOW_CUSTODY=on",
            "a ctxflow API key in the exporter headers" if has_key else f"host {host}",
        )
        return True
    if inspected is None:
        _log.warning(
            "CTXFLOW_CUSTODY=collector: this exporter (%s) cannot be inspected, so the check "
            "used the OTEL_EXPORTER_OTLP_* variables only. It must send to your ctxflow collector",
            type(exporter).__name__,
        )
        return False
    if host and not _is_private(host):
        _log.warning(
            "CTXFLOW_CUSTODY=collector: the SDK does not remove content and exports to %s, "
            "which is not a private address. It must be your ctxflow collector",
            host,
        )
    else:
        _log.warning(
            "CTXFLOW_CUSTODY=collector: the SDK does not remove content. Export only to a "
            "ctxflow collector in your network running the custody config, which strips it "
            "before ctxflow-core"
        )
    return False
