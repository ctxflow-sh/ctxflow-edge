"""`CtxflowMiddleware`: starts the ctxflow SDK and marks the runs of an agent with their end user.

It only wraps the model call, so it adds no node to the graph of the agent. The span that is
active there belongs to the run, and ctxflow gives its end user to the whole turn.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Awaitable, Callable
from typing import Final

import ctxflow_otel
from ctxflow_otel.langchain import instrument_langchain
from ctxflow_semconv import END_USER_ID
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from langgraph.typing import ContextT
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from typing_extensions import TypeVar

_log = logging.getLogger(__name__)
_MAX_LENGTH: Final = 256  # the longest identity value ctxflow takes
_RULE: Final = f"text of 1 to {_MAX_LENGTH} characters without surrounding whitespace"
_warned: Final = threading.Event()

ResponseT = TypeVar("ResponseT")


def _is_id(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _MAX_LENGTH and value == value.strip()


def _warn_once(reason: str) -> None:
    if not _warned.is_set():
        _warned.set()
        _log.warning("CtxflowMiddleware: no end user written, %s (logged once)", reason)


class CtxflowMiddleware(AgentMiddleware[AgentState[ResponseT], ContextT, ResponseT]):
    """Send the runs of a LangChain agent to ctxflow as turns.

    The constructor starts the ctxflow SDK (`ctxflow_otel.init()`, configured by the `OTEL_*`
    variables) and the LangChain instrumentation. Both are safe to call more than once.

    `end_user_id` is the end user of a run: a text, or a function of the LangGraph `Runtime` that
    returns it (None for a run with no end user). An end user that the run already has, for
    example from `ctxflow_otel.conversation(...)`, is kept.
    """

    def __init__(
        self, *, end_user_id: str | Callable[[Runtime[ContextT]], str | None] | None = None
    ) -> None:
        """Start ctxflow; `ValueError` for a text `end_user_id` that is not a valid id."""
        super().__init__()
        if end_user_id is not None and not callable(end_user_id) and not _is_id(end_user_id):
            raise ValueError(f"end_user_id must be a function or {_RULE}")
        self._end_user_id = end_user_id
        # `init()` raises with the SDK disabled: there is no provider to install.
        if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() != "true":
            ctxflow_otel.init()
        instrument_langchain()

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        """Mark the run with its end user, then call the model."""
        self._mark_end_user(request.runtime)
        return handler(request)

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT] | AIMessage | ExtendedModelResponse[ResponseT]:
        """Mark the run with its end user, then call the model."""
        self._mark_end_user(request.runtime)
        return await handler(request)

    def _mark_end_user(self, runtime: Runtime[ContextT]) -> None:
        """Write the end user on the active span. Never raises."""
        span = trace.get_current_span()
        if self._end_user_id is None or not span.is_recording():
            return
        if isinstance(span, ReadableSpan) and END_USER_ID in (span.attributes or {}):
            return
        value: object = self._end_user_id
        if callable(self._end_user_id):
            try:
                value = self._end_user_id(runtime)
            except Exception as exc:
                _warn_once(f"the end_user_id function raised {type(exc).__name__}")
                return
        if value is None:
            return
        if isinstance(value, str) and _is_id(value):
            span.set_attribute(END_USER_ID, value)
        else:
            _warn_once(f"the end_user_id function must return {_RULE}")
