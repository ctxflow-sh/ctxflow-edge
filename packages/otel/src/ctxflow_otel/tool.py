"""`tool()`: mark one tool call by hand, as an `execute_tool <name>` span.

Use it when no instrumented framework makes a span for the tool calls of an agent. It works as a
context manager (`with` or `async with`) and as a decorator of a sync or async function.
"""

import functools
import inspect
from collections.abc import Awaitable, Callable
from contextvars import Token
from types import TracebackType
from typing import ParamSpec, Self, TypeVar, overload

from ctxflow_semconv import (
    CTXFLOW_TOOL_NAME,
    OPERATION_EXECUTE_TOOL,
    TOOL_CALL_ID,
    TOOL_KIND,
    ToolKind,
)
from opentelemetry.context import Context
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._scope import end_current_span, start_current_span
from ctxflow_otel.agent_turn import _error_type

__all__ = ["tool"]

_P = ParamSpec("_P")
_R = TypeVar("_R")


class tool:
    """The span `execute_tool <name>` is current inside a block, or around each call of a function.

    The span carries `ctxflow.tool.kind` (`tool`), `ctxflow.tool.name` and, when you pass it,
    `ctxflow.tool.call_id` (the id the model gave to the call). On success its status is OK. An
    exception is recorded (exception event, ERROR status, `error.type`) and propagates unchanged.

    As a decorator it opens one span per call, and the function keeps its name, signature and
    docstring: `@tool("lookup")` on `def lookup(query: str) -> str` works for sync and async
    functions. As a context manager use it once.
    """

    def __init__(self, name: str, call_id: str | None = None) -> None:
        """Check the arguments here, where the call is written."""
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a non-empty string")
        if call_id is not None and (not isinstance(call_id, str) or not call_id):
            raise ValueError("call_id must be a non-empty string or None")
        self._name = name
        self._call_id = call_id
        self._span: Span | None = None
        self._token: Token[Context] | None = None

    def __enter__(self) -> Self:
        """Start the span and make it the current one."""
        if self._span is not None:
            raise RuntimeError("a tool span is used once")
        attributes: dict[str, AttributeValue] = {
            TOOL_KIND: ToolKind.TOOL.value,
            CTXFLOW_TOOL_NAME: self._name,
        }
        if self._call_id is not None:
            attributes[TOOL_CALL_ID] = self._call_id
        self._span, self._token = start_current_span(
            f"{OPERATION_EXECUTE_TOOL} {self._name}", attributes
        )
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Set OK or mark the error, end the span and restore the context."""
        span = self._span
        if span is None:
            raise RuntimeError("the tool span has not started")
        if exc is None:
            span.set_status(Status(StatusCode.OK))
        else:
            span.set_attribute("error.type", _error_type(exc))
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
        if self._token is not None:
            end_current_span(span, self._token)

    async def __aenter__(self) -> Self:
        """Open the span (it never blocks)."""
        return self.__enter__()

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Close the span (it never blocks)."""
        self.__exit__(kind, exc, trace_back)

    @overload
    def __call__(self, fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]: ...

    @overload
    def __call__(self, fn: Callable[_P, _R]) -> Callable[_P, _R]: ...

    def __call__(self, fn: Callable[_P, object]) -> Callable[_P, object]:
        """Decorate `fn`: each call runs inside its own `tool(name, call_id)` span."""
        name, call_id = self._name, self._call_id
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args: _P.args, **kwargs: _P.kwargs) -> object:
                async with tool(name, call_id):
                    return await fn(*args, **kwargs)

            return async_wrapper

        @functools.wraps(fn)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> object:
            with tool(name, call_id):
                return fn(*args, **kwargs)

        return wrapper
