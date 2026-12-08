"""`conversation()`: a `conversation` span that marks the conversation, plus baggage by default."""

from contextvars import ContextVar, Token
from typing import Self

from ctxflow_semconv import (
    CONVERSATION_ID,
    CONVERSATION_SPAN,
    CONVERSATION_TITLE,
    END_USER_ID,
)
from opentelemetry import baggage, context
from opentelemetry.context import Context
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._scope import AsyncScope, end_current_span, mark_error, start_current_span
from ctxflow_otel.identity import _TITLE_CONTEXT_KEY, MAX_VALUE_LENGTH

__all__ = ["conversation"]

# Entry stack per execution context: concurrent tasks each get their own copy, so one
# `conversation` instance can be entered from several tasks without mixing their spans and tokens.
_entries: ContextVar[tuple[tuple[Span, Token[Context]], ...]] = ContextVar(
    "ctxflow_conversation_entries"
)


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
    """Context manager: the span `conversation` is current inside, and it marks the conversation.

    The span (kind INTERNAL) carries `ctxflow.conversation.id` and, when passed,
    `ctxflow.end_user.id` (`end_user_id`) and `ctxflow.conversation.title`. An exception
    in the block is recorded, marks the span as an error and propagates. Works with `with` and
    `async with`, nests and restores the context on exit, and may be entered concurrently.

    With `propagate=True` (the default) the id and the optional keys also go in the baggage, so
    `IdentityProcessor` copies them to every span inside and they travel to other services; the
    inner block overrides the keys it sets and keeps the rest. With `propagate=False` the mark is
    on the span alone and the block drops the outer conversation keys. Values are validated
    (non-empty, trimmed, at most 256 characters). `title`: trimmed, process-local, never baggage.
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
        """The context for the block: the baggage and the title, as they are to be inherited."""
        ctx = context.get_current()
        if not self._propagate:
            # The block does not inherit the outer conversation: no conversation key below.
            for key in (CONVERSATION_ID, END_USER_ID):
                ctx = baggage.remove_baggage(key, ctx)
            return context.set_value(_TITLE_CONTEXT_KEY, None, ctx)
        previous_id = baggage.get_baggage(CONVERSATION_ID, ctx)
        for key, value in self._values.items():
            ctx = baggage.set_baggage(key, value, ctx)
        if self._title is not None:
            return context.set_value(_TITLE_CONTEXT_KEY, self._title, ctx)
        if previous_id != self._values[CONVERSATION_ID]:
            # A different conversation does not inherit the title of the outer one.
            return context.set_value(_TITLE_CONTEXT_KEY, None, ctx)
        return ctx

    def _attributes(self) -> dict[str, AttributeValue]:
        attributes: dict[str, AttributeValue] = dict(self._values)
        if self._title is not None:
            attributes[CONVERSATION_TITLE] = self._title
        return attributes

    def __enter__(self) -> Self:
        """Start the `conversation` span and make it the current one."""
        entry = start_current_span(CONVERSATION_SPAN, self._attributes(), self._context())
        _entries.set((*_entries.get(()), entry))
        return self

    def __exit__(self, kind: object, exc: BaseException | None, trace_back: object) -> None:
        """Mark an error, end the span and restore the previous context."""
        *rest, (span, token) = _entries.get()
        _entries.set(tuple(rest))
        if exc is not None:
            mark_error(span, exc)
        end_current_span(span, token)
