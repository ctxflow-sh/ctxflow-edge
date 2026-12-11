"""`conversation()`: marks the spans of a block with the conversation; it opens no span."""

from contextvars import ContextVar, Token
from typing import Self

from ctxflow_semconv import CONVERSATION_ID, END_USER_ID
from opentelemetry import baggage, context
from opentelemetry.context import Context

from ctxflow_otel._scope import AsyncScope
from ctxflow_otel.identity import _CONVERSATION_CONTEXT_KEY, _TITLE_CONTEXT_KEY, MAX_VALUE_LENGTH

__all__ = ["conversation"]

# Token stack per execution context: concurrent tasks each get their own copy, so one
# `conversation` instance can be entered from several tasks without mixing their tokens.
_entries: ContextVar[tuple[Token[Context], ...]] = ContextVar("ctxflow_conversation_entries")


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


class conversation(AsyncScope):  # noqa: N801
    """Context manager: marks the spans started in the block with the conversation. No span.

    The marks are `ctxflow.conversation.id` and, when passed, `ctxflow.end_user.id` and
    `ctxflow.conversation.title`; `IdentityProcessor` copies them to every span that starts inside.
    A turn (`agent_turn`) opened there starts a trace when no span is active, so two turns are two
    traces with the same conversation id. An exception propagates unchanged. Works with `with` and
    `async with`, nests, and may be entered concurrently.

    With `propagate=True` (the default) the keys go in the baggage and travel to other services; the
    inner block overrides the keys it sets and keeps the rest. With `propagate=False` they are in
    the process-local context only: this process's spans carry them, the baggage does not, and the
    block does not inherit the outer conversation. `title` is trimmed and process-local in both
    modes, never baggage (free text may name a person). Values: non-empty, trimmed, at most 256.
    """

    def __init__(
        self,
        conversation_id: str,
        end_user_id: str | None = None,
        title: str | None = None,
        *,
        propagate: bool = True,
    ) -> None:
        self._values: dict[str, str] = {CONVERSATION_ID: _check("conversation_id", conversation_id)}
        if end_user_id is not None:
            self._values[END_USER_ID] = _check("end_user_id", end_user_id)
        self._title = _check_title(title) if title is not None else None
        self._propagate = propagate

    def _context(self) -> Context:
        """The context for the block: the baggage and the local marks to be inherited."""
        ctx = context.get_current()
        if not self._propagate:
            # The block does not inherit the outer conversation: no conversation key in the baggage.
            for key in (CONVERSATION_ID, END_USER_ID):
                ctx = baggage.remove_baggage(key, ctx)
            ctx = context.set_value(_CONVERSATION_CONTEXT_KEY, dict(self._values), ctx)
            return context.set_value(_TITLE_CONTEXT_KEY, self._title, ctx)
        previous_id = baggage.get_baggage(CONVERSATION_ID, ctx)
        for key, value in self._values.items():
            ctx = baggage.set_baggage(key, value, ctx)
        # The baggage carries the marks now: a local mark of an outer block must not hide them.
        ctx = context.set_value(_CONVERSATION_CONTEXT_KEY, None, ctx)
        if self._title is not None:
            return context.set_value(_TITLE_CONTEXT_KEY, self._title, ctx)
        if previous_id != self._values[CONVERSATION_ID]:
            # A different conversation does not inherit the title of the outer one.
            return context.set_value(_TITLE_CONTEXT_KEY, None, ctx)
        return ctx

    def __enter__(self) -> Self:
        """Make the marks current."""
        _entries.set((*_entries.get(()), context.attach(self._context())))
        return self

    def __exit__(self, kind: object, exc: BaseException | None, trace_back: object) -> None:
        """Restore the previous context. An exception is not touched: it propagates."""
        *rest, token = _entries.get()
        _entries.set(tuple(rest))
        context.detach(token)
