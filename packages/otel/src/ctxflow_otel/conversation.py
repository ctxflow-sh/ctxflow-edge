"""`conversation()`: put the identity keys in the baggage for the duration of a block."""

from contextvars import Token
from types import TracebackType
from typing import Self

from ctxflow_semconv import GEN_AI_CONVERSATION_ID, SESSION_ID, TURN, USER_ID
from opentelemetry import baggage, context
from opentelemetry.context import Context

__all__ = ["conversation"]


class conversation:  # noqa: N801
    """Context manager: set `gen_ai.conversation.id` (and the optional identity
    keys) in the baggage. `IdentityProcessor` copies them to every span started inside, and the
    baggage propagator carries them to other services (HTTP headers, MCP `params._meta`).

    Works with `with` and `async with`, nests (the inner block overrides the keys it sets and
    keeps the rest), and restores the previous context on exit. Keys passed as `None` are left
    as they are."""

    def __init__(
        self,
        conversation_id: str,
        user_id: str | None = None,
        session_id: str | None = None,
        turn: int | None = None,
    ) -> None:
        if turn is not None and (isinstance(turn, bool) or turn < 0):
            raise ValueError("turn must be a non-negative int")
        self._values: dict[str, str] = {GEN_AI_CONVERSATION_ID: conversation_id}
        if user_id is not None:
            self._values[USER_ID] = user_id
        if session_id is not None:
            self._values[SESSION_ID] = session_id
        if turn is not None:
            self._values[TURN] = str(turn)
        self._tokens: list[Token[Context]] = []

    def _context(self) -> Context:
        ctx = context.get_current()
        for key, value in self._values.items():
            ctx = baggage.set_baggage(key, value, ctx)
        return ctx

    def __enter__(self) -> Self:
        self._tokens.append(context.attach(self._context()))
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        context.detach(self._tokens.pop())

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, tb)
