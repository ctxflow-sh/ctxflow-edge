"""`agent_turn()`: mark one agent turn by hand, as an `invoke_agent <agent>` span (GenAI semconv).

The LLM calls started inside nest under the span, and the core makes the turn of the conversation
from it. It is the same span the PHP `agentTurn()` makes; use it when no instrumented agent
framework makes one for you.
"""

from contextvars import Token
from types import TracebackType
from typing import Self

from ctxflow_semconv import GEN_AI_OPERATION, OPERATION_INVOKE_AGENT
from opentelemetry.context import Context
from opentelemetry.trace import Span, Status, StatusCode

from ctxflow_otel._scope import AsyncScope, end_current_span, start_current_span

__all__ = ["agent_turn"]

# OpenInference content keys: the question and the answer of the turn (plain text).
_INPUT_VALUE = "input.value"
_OUTPUT_VALUE = "output.value"


def _error_type(exc: BaseException) -> str:
    """The class of `exc` as `module.Name` (bare name for built-ins and classes of a script)."""
    cls = type(exc)
    if cls.__module__ in ("builtins", "__main__"):
        return cls.__qualname__
    return f"{cls.__module__}.{cls.__qualname__}"


class agent_turn(AsyncScope):
    """Context manager (`with` or `async with`): the span `invoke_agent <agent>` is current inside.

    An exception in the block is recorded (exception event, ERROR status, `error.type`) and
    propagates unchanged. `error.type` is the class of the exception: its module and name
    (`pkg.mod.Error`), or the bare name for a built-in class. Use it once.

    `turn.set_input(question)` and `turn.set_output(answer)` set `input.value` and `output.value`
    on the span, as plain text (a non-`str` raises `ValueError`). They are content keys like any
    other; the SDK does not drop or mask them.
    """

    def __init__(self, agent: str) -> None:
        """Check the agent name here, where the call is written."""
        if not isinstance(agent, str) or not agent:
            raise ValueError("agent must be a non-empty string")
        self._agent = agent
        self._span: Span | None = None
        self._token: Token[Context] | None = None
        self._ended = False

    def __enter__(self) -> Self:
        """Start the span and make it the current one."""
        if self._span is not None:
            raise RuntimeError("an agent turn is used once")
        self._span, self._token = start_current_span(
            f"invoke_agent {self._agent}",
            {GEN_AI_OPERATION: OPERATION_INVOKE_AGENT, "gen_ai.agent.name": self._agent},
        )
        return self

    def set_input(self, text: str) -> None:
        """Set `input.value` (the question, plain text); `RuntimeError` outside the block."""
        self._set_text(_INPUT_VALUE, text)

    def set_output(self, text: str) -> None:
        """Set `output.value` (the answer, plain text); `RuntimeError` outside the block."""
        self._set_text(_OUTPUT_VALUE, text)

    def _set_text(self, key: str, text: str) -> None:
        span = self._span
        if span is None:
            raise RuntimeError("the agent turn has not started")
        if self._ended:
            raise RuntimeError("the agent turn has ended")
        if not isinstance(text, str):
            raise ValueError(f"{key} must be a string")
        span.set_attribute(key, text)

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
        self._ended = True
        if self._token is not None:
            end_current_span(span, self._token)
