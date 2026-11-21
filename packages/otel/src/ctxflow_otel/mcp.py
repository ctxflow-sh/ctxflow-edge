"""MCP support: context propagation (trace + baggage in `params._meta`) and a stdio child env.

Needs the `[mcp]` extra. Propagation itself is done by `openinference-instrumentation-mcp`,
which injects/extracts through the global propagator, so the baggage travels as long as the
propagators include `baggage` (the OpenTelemetry default).
"""

import logging
import os
from typing import Final

__all__ = ["child_env", "instrument_mcp"]

_log = logging.getLogger(__name__)
_PREFIXES: Final = ("OTEL_", "CTXFLOW_")


def instrument_mcp() -> bool:
    """Instrument the MCP SDK for context propagation. Idempotent.

    The MCP transports are replaced in their modules: a name bound earlier (`from
    mcp.client.stdio import stdio_client`, or FastMCP imported before this call for a stdio
    server) stays uninstrumented. Call this before importing them, or use module attributes.

    Returns False (and does nothing) if the `[mcp]` extra is not installed. `init()` calls this;
    `ctxflow-instrument` gets the same instrumentor through its entry point. `attach()` does
    not: it only adds processors to a provider you own, so call this yourself if you want MCP.
    """
    try:
        from openinference.instrumentation.mcp import MCPInstrumentor
    except ImportError:
        return False
    MCPInstrumentor().instrument()
    return True


def child_env(service_name: str | None = None) -> dict[str, str]:
    """Environment for a stdio MCP server started by this process (`StdioServerParameters.env`).

    `stdio_client` hands the child only a minimal environment, so the child would lose its
    exporter settings. This forwards every `OTEL_*` and `CTXFLOW_*` variable, sets the child's own
    `OTEL_SERVICE_NAME` if given, and defaults to a short batch delay and export timeout: the
    MCP SDK closes the child's stdin, waits 2 s and then sends SIGTERM, so spans still queued at
    that point are lost.

    WARNING: this forwards secrets too (OTLP headers, `CTXFLOW_HMAC_KEY`). Use it only with
    servers you trust.
    """
    env = {k: v for k, v in os.environ.items() if k.startswith(_PREFIXES)}
    if service_name is not None:
        env["OTEL_SERVICE_NAME"] = service_name
    env.setdefault("OTEL_BSP_SCHEDULE_DELAY", "200")
    env.setdefault("OTEL_EXPORTER_OTLP_TIMEOUT", "1500")
    return env
