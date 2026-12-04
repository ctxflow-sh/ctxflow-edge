"""`conversation()`: put the identity keys in the baggage for the duration of a block."""

from contextvars import ContextVar, Token
from types import TracebackType
from typing import Self

from ctxflow_semconv import GEN_AI_CONVERSATION_ID, SESSION_ID, TURN, USER_ID
from opentelemetry import baggage, context
from opentelemetry.context import Context

from ctxflow_otel.identity import _TITLE_CONTEXT_KEY, MAX_VALUE_LENGTH, _as_turn

__all__ = ["conversation"]

# Token stack per execution context: concurrent tasks each get their own copy, so one
# `conversation` instance can be entered from several tasks without mixing their tokens.
_tokens: ContextVar[tuple[Token[Context], ...]] = ContextVar("ctxflow_conversation_tokens")


def _check(name: str, value: str) -> str:
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty, without leading or trailing whitespace")
    if len(value) > MAX_VALUE_LENGTH:
        raise ValueError(f"{name} is longer than {MAX_VALUE_LENGTH} characters")
    return value


def _check_title(value: str) -> str:
    """The title trimmed (free text, often user input); only empty or too long is an error."""
    title = value.strip()
    if not title:
        raise ValueError("title must be non-empty after trimming")
    if len(title) > MAX_VALUE_LENGTH:
        raise ValueError(f"title is longer than {MAX_VALUE_LENGTH} characters")
    return title


class conversation:  # noqa: N801
    """Context manager: set `gen_ai.conversation.id` (and the optional identity keys) in the
    baggage. `IdentityProcessor` copies them to every span started inside, and the baggage
    propagator carries them to other services (HTTP headers, MCP `params._meta`).

    Works with `with` and `async with`, nests (the inner block overrides the keys it sets and
    keeps the rest) and restores the previous context on exit. The same instance may be entered
    from concurrent tasks. Keys passed as `None` are left as they are. Values are validated like
    `IdentityProcessor` does (non-empty, trimmed, at most 256 characters, `turn` an int64 >= 0),
    so a bad value fails here instead of being dropped silently later.

    `title` (optional, trimmed here: only an empty or over-long one is rejected) goes on every
    span inside as `ctxflow.conversation.title`, from a process-local context key, never the
    baggage. A nested block with the same id inherits it, another id starts without one, an inner
    `title` wins.
    """

    def __init__(
        self,
        conversation_id: str,
        user_id: str | None = None,
        session_id: str | None = None,
        turn: int | None = None,
        title: str | None = None,
    ) -> None:
        self._values: dict[str, str] = {
            GEN_AI_CONVERSATION_ID: _check("conversation_id", conversation_id)
        }
        if user_id is not None:
            self._values[USER_ID] = _check("user_id", user_id)
        if session_id is not None:
            self._values[SESSION_ID] = _check("session_id", session_id)
        if turn is not None:
            if _as_turn(turn) is None:
                raise ValueError("turn must be an int in [0, 2**63-1]")
            self._values[TURN] = str(turn)
        self._title = _check_title(title) if title is not None else None

    def __enter__(self) -> Self:
        ctx = context.get_current()
        previous_id = baggage.get_baggage(GEN_AI_CONVERSATION_ID, ctx)
        for key, value in self._values.items():
            ctx = baggage.set_baggage(key, value, ctx)
        if self._title is not None:
            ctx = context.set_value(_TITLE_CONTEXT_KEY, self._title, ctx)
        elif previous_id != self._values[GEN_AI_CONVERSATION_ID]:
            # A different conversation does not inherit the title of the outer one.
            ctx = context.set_value(_TITLE_CONTEXT_KEY, None, ctx)
        _tokens.set((*_tokens.get(()), context.attach(ctx)))
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        *rest, token = _tokens.get()
        _tokens.set(tuple(rest))
        context.detach(token)

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, tb)
