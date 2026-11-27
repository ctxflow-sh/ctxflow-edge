"""MCP support: context propagation (trace + baggage in `params._meta`) and a stdio child env.

Needs the `[mcp]` extra. Propagation goes through the global propagator, so the baggage travels
as long as the propagators include `baggage` (the OpenTelemetry default).

- MCP 1.x does not propagate: `openinference-instrumentation-mcp` injects and extracts.
- MCP 2.x propagates natively: the client injects into `params._meta` and the server starts its
  span as a child of the extracted context. But the server uses that context only as the span's
  parent, so handlers see the trace and not the baggage. For 2.x this module adds a server
  middleware that attaches the incoming baggage, and does not apply the openinference
  instrumentation (it would inject a second time).
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Final

from opentelemetry import baggage, context, propagate
from opentelemetry.context import Context
from opentelemetry.instrumentation.dependencies import DependencyConflictError

if TYPE_CHECKING:
    from mcp.server.context import CallNext, HandlerResult, ServerRequestContext

__all__ = ["child_env", "instrument_mcp", "native_propagation"]

_log = logging.getLogger(__name__)
_PREFIXES: Final = ("OTEL_", "CTXFLOW_")
_patched = {"server": False, "warned": False}


def native_propagation() -> bool:
    """True if the installed MCP SDK propagates trace context natively (2.x).

    Feature detection: 2.x has `mcp/shared/_otel.py`, 1.x does not. It reads the files, because
    importing `mcp` would load its transports before the 1.x instrumentation can replace them.
    """
    spec = find_spec("mcp")
    if spec is None:
        return False
    roots = spec.submodule_search_locations or ()
    return any(Path(root, "shared", "_otel.py").is_file() for root in roots)


class _BaggageMiddleware:
    """MCP 2.x server middleware: attach the baggage of `params._meta` to the handler context."""

    async def __call__(
        self, ctx: ServerRequestContext[object, object], call_next: CallNext
    ) -> HandlerResult:
        incoming = baggage.get_all(propagate.extract(ctx.meta or {}, context=Context()))
        if not incoming:
            return await call_next(ctx)
        merged = context.get_current()
        for key, value in incoming.items():
            merged = baggage.set_baggage(key, value, merged)
        token = context.attach(merged)
        try:
            return await call_next(ctx)
        finally:
            context.detach(token)


def _install_baggage_middleware() -> None:
    """Add `_BaggageMiddleware` first (outermost) to the server of each MCP 2.x connection."""
    from mcp.server.runner import ServerRunner  # noqa: PLC0415  # lazy: loads the server modules

    if _patched["server"]:
        return
    _patched["server"] = True

    def with_middleware(init: Callable[..., None]) -> Callable[..., None]:
        @functools.wraps(init)
        def wrapper(self: object, *args: object, **kwargs: object) -> None:
            init(self, *args, **kwargs)
            middleware = getattr(getattr(self, "server", None), "middleware", None)
            if not isinstance(middleware, list):
                if not _patched["warned"]:
                    _patched["warned"] = True
                    _log.warning("MCP server has no middleware list: no identity in handlers")
                return
            if not any(isinstance(m, _BaggageMiddleware) for m in middleware):
                middleware.insert(0, _BaggageMiddleware())

        return wrapper

    setattr(ServerRunner, "__init__", with_middleware(ServerRunner.__init__))  # noqa: B010


def instrument_mcp() -> bool:
    """Make MCP propagate trace context and baggage, exactly once. Idempotent.

    With MCP 1.x (1.24+) the transports are replaced in their modules: a name bound earlier (`from
    mcp.client.stdio import stdio_client`, or FastMCP imported before this call for a stdio
    server) stays uninstrumented. Call this before importing them, or use module attributes.
    With MCP 2.x (native propagation) there is no import order to respect: every connection of a
    server attaches the incoming baggage, and the openinference instrumentation is not used.

    Returns False (and does nothing) if MCP is not installed or, with MCP 1.x, if a compatible
    `openinference-instrumentation-mcp` is not; with 2.x that package is not used. `init()` calls
    this; `ctxflow-instrument` does it in its configurator. `attach()` does not: it only adds
    processors to a provider you own, so call this yourself if you want MCP.
    """
    if native_propagation():
        try:
            _install_baggage_middleware()
        except (ImportError, AttributeError) as e:
            _log.warning(
                "MCP 2.x baggage middleware not installed (%s): handler spans carry no identity", e
            )
            return False
        return True
    try:
        from openinference.instrumentation.mcp import MCPInstrumentor  # noqa: PLC0415
    except ImportError:
        return False
    try:
        MCPInstrumentor().instrument(raise_exception_on_conflict=True)
    except DependencyConflictError as e:
        _log.warning("MCP not instrumented: %s", e)
        return False
    return True


def child_env(service_name: str | None = None) -> dict[str, str]:
    """Environment for a stdio MCP server started by this process (`StdioServerParameters.env`).

    `stdio_client` hands the child only a minimal environment, so the child would lose its
    exporter settings. This forwards every `OTEL_*` and `CTXFLOW_*` variable, sets the child's own
    `OTEL_SERVICE_NAME` if given, and defaults to a short batch delay and export timeout: the
    MCP SDK closes the child's stdin, waits 2 s and then sends SIGTERM, so spans still queued at
    that point are lost.

    WARNING: this forwards secrets too (OTLP headers, the core API key). Use it only with
    servers you trust.
    """
    env = {k: v for k, v in os.environ.items() if k.startswith(_PREFIXES)}
    if service_name is not None:
        env["OTEL_SERVICE_NAME"] = service_name
    env.setdefault("OTEL_BSP_SCHEDULE_DELAY", "200")
    env.setdefault("OTEL_EXPORTER_OTLP_TIMEOUT", "1500")
    return env
