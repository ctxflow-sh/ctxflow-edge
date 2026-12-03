"""`agent_turn()`: mark one agent turn by hand, as an `invoke_agent <agent>` span (GenAI semconv).

The LLM calls started inside nest under the span, and the core makes the turn of the conversation
from it. It is the same span the PHP `agentTurn()` makes; use it when no instrumented agent
framework makes one for you.
"""

from contextvars import Token
from importlib.metadata import version
from types import TracebackType
from typing import Self

from ctxflow_semconv import GEN_AI_OPERATION, OPERATION_INVOKE_AGENT
from opentelemetry import context, trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from ctxflow_otel.pipeline import _AsyncScope

__all__ = ["agent_turn"]


def _error_type(exc: BaseException) -> str:
    """The class of `exc` as `module.Name` (bare name for built-ins and classes of a script)."""
    cls = type(exc)
    if cls.__module__ in ("builtins", "__main__"):
        return cls.__qualname__
    return f"{cls.__module__}.{cls.__qualname__}"


class agent_turn(_AsyncScope):
    """Context manager (`with` or `async with`): the span `invoke_agent <agent>` is current inside.

    An exception in the block is recorded (exception event, ERROR status, `error.type`) and
    propagates unchanged. `error.type` is the class of the exception: its module and name
    (`pkg.mod.Error`), or the bare name for a built-in class. Use it once.
    """

    def __init__(self, agent: str) -> None:
        """Check the agent name here, where the call is written."""
        if not isinstance(agent, str) or not agent:
            raise ValueError("agent must be a non-empty string")
        self._agent = agent
        self._span: Span | None = None
        self._token: object = None

    def __enter__(self) -> Self:
        """Start the span and make it the current one."""
        if self._span is not None:
            raise RuntimeError("an agent turn is used once")
        tracer = trace.get_tracer("ctxflow_otel", version("ctxflow-otel"))
        self._span = tracer.start_span(
            f"invoke_agent {self._agent}",
            kind=SpanKind.INTERNAL,
            attributes={
                GEN_AI_OPERATION: OPERATION_INVOKE_AGENT,
                "gen_ai.agent.name": self._agent,
            },
            record_exception=False,
            set_status_on_exception=False,
        )
        self._token = context.attach(trace.set_span_in_context(self._span))
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Mark an error, end the span and restore the context."""
        span = self._span
        if span is None:
            raise RuntimeError("the agent turn has not started")
        if exc is not None:
            span.set_attribute("error.type", _error_type(exc))
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
        if isinstance(self._token, Token):
            context.detach(self._token)
        span.end()
