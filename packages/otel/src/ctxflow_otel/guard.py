"""Fail-closed guard for `CTXFLOW_CUSTODY=collector` (ADR-006).

In that mode the SDK leaves content to a collector in the customer's network. If the exporter in
fact sends to ctxflow itself (a ctxflow key in the headers, or a `*.ctxflow.sh` host), content
would reach the SaaS: custody then stays on and an error is logged.
"""

import ipaddress
import logging
import os
from collections.abc import Mapping
from typing import Final
from urllib.parse import unquote, urlparse

from opentelemetry.sdk.trace.export import SpanExporter

__all__ = ["keep_custody"]

_log = logging.getLogger(__name__)
_SAAS_DOMAIN: Final = "ctxflow.sh"
_ENDPOINT_VARS: Final = ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT")
_HEADER_VARS: Final = ("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS")


def _is_saas(host: str) -> bool:
    return host == _SAAS_DOMAIN or host.endswith("." + _SAAS_DOMAIN)


def _is_private(host: str) -> bool:
    """Loopback, private or link-local address, `localhost`, or a bare name (a compose service)."""
    if host == "localhost" or ("." not in host and ":" not in host):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def _endpoint(env: Mapping[str, str], exporter: SpanExporter) -> str | None:
    for name in _ENDPOINT_VARS:
        if env.get(name):
            return env[name]
    found = getattr(exporter, "_endpoint", None)  # OTLP exporters built in code (`attach`)
    return found if isinstance(found, str) else None


def _has_ctxflow_key(env: Mapping[str, str]) -> bool:
    return any("bearer ctx_" in unquote(env.get(name, "")).lower() for name in _HEADER_VARS)


def keep_custody(exporter: SpanExporter, env: Mapping[str, str] | None = None) -> bool:
    """True when the SDK must strip content although `CTXFLOW_CUSTODY=collector` is set.

    Logs once per exporter: an ERROR (and True) when it carries a ctxflow key or points at
    ctxflow's SaaS; a WARNING when the host is neither private nor ctxflow's (a collector on a
    public name is legitimate, but nobody checks it); a reminder otherwise.
    """
    source = os.environ if env is None else env
    endpoint = _endpoint(source, exporter)
    host = (urlparse(endpoint).hostname or "").lower() if endpoint else ""
    if _has_ctxflow_key(source) or _is_saas(host):
        _log.error(
            "CTXFLOW_CUSTODY=collector ignored: this exporter sends to ctxflow itself (%s). "
            "Content is still removed by the SDK. Point the app at your own ctxflow collector, "
            "which holds the key and strips content, or unset CTXFLOW_CUSTODY",
            "a ctxflow API key in the exporter headers"
            if _has_ctxflow_key(source)
            else f"host {host}",
        )
        return True
    if host and not _is_private(host):
        _log.warning(
            "CTXFLOW_CUSTODY=collector: the SDK does not remove content and exports to %s, "
            "which is not a private address. It must be your ctxflow collector",
            host,
        )
    else:
        _log.warning(
            "CTXFLOW_CUSTODY=collector: the SDK does not remove content. Export only to a "
            "ctxflow collector in your network, which strips it before ctxflow-core"
        )
    return False
