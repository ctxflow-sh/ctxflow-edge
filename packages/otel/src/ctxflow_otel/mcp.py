"""MCP support: context propagation (trace + baggage in `params._meta`) and a stdio child env.

Needs the `[mcp]` extra. Propagation goes through the global propagator, so the baggage travels
as long as the propagators include `baggage` (the OpenTelemetry default).

- MCP 1.x does not propagate: `openinference-instrumentation-mcp` injects and extracts.
- MCP 2.x propagates natively: the client injects into `params._meta` and the server starts its
  span as a child of the extracted context. But the server uses that context only as the span's
  parent, so handlers see the trace and not the baggage. For 2.x this module adds a server
  middleware that attaches the incoming baggage, and does not apply the openinference
  instrumentation (it would inject a second time).
- MCP 2.x tool spans carry no arguments or result. The server span of `tools/call` is the
  `execute_tool` span the core reads as the tool call, so a second server middleware, inside the
  one that makes that span, records them on it (`gen_ai.tool.call.arguments` and `.result`).
"""

from __future__ import annotations

import functools
import json
import logging
import os
from collections.abc import Callable, Mapping
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Final

from opentelemetry import baggage, context, propagate, trace
from opentelemetry.context import Context
from opentelemetry.instrumentation.dependencies import DependencyConflictError
from opentelemetry.trace import Span

if TYPE_CHECKING:
    from mcp.server.context import CallNext, HandlerResult, ServerRequestContext

__all__ = ["child_env", "instrument_mcp", "native_propagation"]

_log = logging.getLogger(__name__)
_PREFIXES: Final = ("OTEL_", "CTXFLOW_")
_patched = {"server": False, "warned": False, "io_warned": False}
# Content keys of the OTel GenAI conventions (not generated constants: the registry lists them only
# as dialect patterns). The core stores them as the tool call's input and output text.
_TOOL_ARGUMENTS: Final = "gen_ai.tool.call.arguments"
_TOOL_RESULT: Final = "gen_ai.tool.call.result"
_OTEL_MIDDLEWARE: Final = "OpenTelemetryMiddleware"  # the MCP server's span middleware (2.x)
# Longest text kept per attribute: the core keeps 64 KiB of a stored text
# (ctxflow-core server/ingest/text.ts) and refuses a request body over 5 MiB (413, not retried).
_MAX_TEXT_BYTES: Final = 64 * 1024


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


def _json(value: object) -> str:
    """Compact JSON of `value`; what JSON cannot encode is written with `str`."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _cap(text: str) -> str:
    """`text` cut to `_MAX_TEXT_BYTES` of UTF-8, on a code point boundary."""
    raw = text.encode("utf-8", "surrogatepass")
    if len(raw) <= _MAX_TEXT_BYTES:
        return text
    return raw[:_MAX_TEXT_BYTES].decode("utf-8", "ignore")


def _block(block: object) -> object:
    """A result content block as text: its text, or a placeholder without a binary payload."""
    if not isinstance(block, Mapping):
        return block
    kind = block.get("type")
    if kind == "text" and isinstance(block.get("text"), str):
        return block["text"]
    payload = block.get("data") if kind in ("image", "audio") else None
    resource = block.get("resource")
    if isinstance(resource, Mapping) and kind == "resource":
        if isinstance(resource.get("text"), str):
            return resource["text"]
        payload = resource.get("blob")
        mime = resource.get("mimeType")
    else:
        mime = block.get("mimeType")
    if isinstance(payload, str):
        size = len(payload) * 3 // 4 - payload[-2:].count("=")
        return f"[{kind} {mime or 'unknown'} {size} bytes]"
    return block


def _result_text(result: object) -> str | None:
    """Text of a final `tools/call` result, or None (no result, or an interim `input_required`).

    All text blocks: joined by a newline. Else the JSON of `content` (binary blocks as a
    placeholder) and of `structuredContent` if present. `result` is what the handler chain
    returns: the wire dict, or a model of it.
    """
    from pydantic import BaseModel  # noqa: PLC0415  # a dependency of mcp, not of this package

    if isinstance(result, BaseModel):
        result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    if not isinstance(result, Mapping) or result.get("resultType") == "input_required":
        return None
    blocks = result.get("content")
    shown = [_block(b) for b in blocks] if isinstance(blocks, list) else []
    if shown and all(isinstance(t, str) for t in shown):
        return _cap("\n".join(str(t) for t in shown))
    out: dict[str, object] = {"content": shown}
    if result.get("structuredContent") is not None:
        out["structuredContent"] = result["structuredContent"]
    return _cap(_json(out))


def _record(span: Span, key: str, text: str | None) -> None:
    """Set `key` on `span` if there is text. A failure is logged once and never raised."""
    try:
        if text is not None:
            span.set_attribute(key, text)
    except Exception:
        if not _patched["io_warned"]:
            _patched["io_warned"] = True
            _log.warning("MCP tool text not recorded", exc_info=True)


class _ToolIOMiddleware:
    """MCP 2.x server middleware: record the arguments and result of `tools/call` on the span.

    It must run inside the MCP span middleware, so that the current span is the `execute_tool`
    span. The text leaves as the tool got and returned it (ADR-016), except that binary payloads
    (image, audio, blob) become a placeholder and each attribute is cut at `_MAX_TEXT_BYTES`. The
    core stores the text or not according to the project's text setting.
    """

    async def __call__(
        self, ctx: ServerRequestContext[object, object], call_next: CallNext
    ) -> HandlerResult:
        span = trace.get_current_span()
        if ctx.method != "tools/call" or not span.is_recording():
            return await call_next(ctx)
        try:
            arguments = (ctx.params or {}).get("arguments")
            _record(span, _TOOL_ARGUMENTS, None if arguments is None else _cap(_json(arguments)))
        except Exception:
            _record_failed()
        result = await call_next(ctx)
        try:
            _record(span, _TOOL_RESULT, _result_text(result))
        except Exception:
            _record_failed()
        return result


def _record_failed() -> None:
    """Log once that the tool text of a call could not be built."""
    if not _patched["io_warned"]:
        _patched["io_warned"] = True
        _log.warning("MCP tool text not recorded", exc_info=True)


def _install_baggage_middleware() -> None:
    """Add the middleware to the server of each MCP 2.x connection.

    The baggage one goes first (outermost), the tool I/O one just inside the MCP span middleware.
    """
    from mcp.server.runner import ServerRunner  # noqa: PLC0415  # lazy: loads the server modules

    if _patched["server"]:
        return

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
            if not any(isinstance(m, _ToolIOMiddleware) for m in middleware):
                # Right after the MCP span middleware (inside it); without it there is no span.
                at = next(
                    (
                        i
                        for i, m in enumerate(middleware)
                        if any(c.__name__ == _OTEL_MIDDLEWARE for c in type(m).__mro__)
                    ),
                    None,
                )
                if at is not None:
                    middleware.insert(at + 1, _ToolIOMiddleware())

        return wrapper

    setattr(ServerRunner, "__init__", with_middleware(ServerRunner.__init__))  # noqa: B010
    _patched["server"] = True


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
