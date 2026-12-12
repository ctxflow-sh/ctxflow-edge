"""`conversation()`: marks the spans of a block with the conversation; it opens no span."""

from contextvars import ContextVar, Token
from typing import Self

from ctxflow_semconv import CONVERSATION_ID, END_USER_ID
from opentelemetry import baggage, context
from opentelemetry.context import Context

from ctxflow_otel._scope import AsyncScope, mark_active_span_error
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


def _text(value: object) -> str | None:
    """`value` if it is text, else None."""
    return value if isinstance(value, str) else None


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
    A turn opened there starts a trace when no span is active. An exception propagates unchanged;
    if a span is active, it is recorded on it. Works with `with` and `async with`.

    The same id as the enclosing conversation (local mark or baggage) reopens it: the outer title
    and end user are kept unless passed. Another id inherits nothing.

    By default (`propagate=False`) the marks are process-local and the outer conversation keys
    leave the baggage inside. `propagate=True` also puts the id and end user in the baggage: plain
    headers to every service called, third parties too. `title` is always process-local.
    """

    def __init__(
        self,
        conversation_id: str,
        end_user_id: str | None = None,
        title: str | None = None,
        *,
        propagate: bool = False,
    ) -> None:
        self._values: dict[str, str] = {CONVERSATION_ID: _check("conversation_id", conversation_id)}
        if end_user_id is not None:
            self._values[END_USER_ID] = _check("end_user_id", end_user_id)
        self._title = _check_title(title) if title is not None else None
        self._propagate = propagate

    @staticmethod
    def _outer(ctx: Context) -> tuple[str | None, str | None, str | None]:
        """The `(id, end user, title)` around `ctx`: the local mark, else the baggage."""
        title = context.get_value(_TITLE_CONTEXT_KEY, ctx)
        local = context.get_value(_CONVERSATION_CONTEXT_KEY, ctx)
        if isinstance(local, dict) and isinstance(local.get(CONVERSATION_ID), str):
            user = local.get(END_USER_ID)
            return local[CONVERSATION_ID], user if isinstance(user, str) else None, _text(title)
        outer_id = baggage.get_baggage(CONVERSATION_ID, ctx)
        return _text(outer_id), _text(baggage.get_baggage(END_USER_ID, ctx)), _text(title)

    def _context(self) -> Context:
        """The context for the block: the baggage and the local marks, with what a reopen keeps."""
        ctx = context.get_current()
        outer_id, outer_user, outer_title = self._outer(ctx)
        same = outer_id == self._values[CONVERSATION_ID]
        values = dict(self._values)
        if END_USER_ID not in values and same and outer_user is not None:
            values[END_USER_ID] = outer_user
        title = self._title if self._title is not None else outer_title if same else None
        for key in (CONVERSATION_ID, END_USER_ID):
            ctx = baggage.remove_baggage(key, ctx)  # the outer keys never leak inside
        if self._propagate:
            for key, value in values.items():
                ctx = baggage.set_baggage(key, value, ctx)
        ctx = context.set_value(_CONVERSATION_CONTEXT_KEY, values, ctx)
        return context.set_value(_TITLE_CONTEXT_KEY, title, ctx)

    def __enter__(self) -> Self:
        """Make the marks current."""
        _entries.set((*_entries.get(()), context.attach(self._context())))
        return self

    def __exit__(self, kind: object, exc: BaseException | None, trace_back: object) -> None:
        """Restore the previous context; record an exception on the active span, if any."""
        *rest, token = _entries.get()
        _entries.set(tuple(rest))
        context.detach(token)
        if exc is not None:
            mark_active_span_error(exc, {CONVERSATION_ID: self._values[CONVERSATION_ID]})
