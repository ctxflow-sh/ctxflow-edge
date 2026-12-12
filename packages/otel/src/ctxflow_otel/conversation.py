"""`conversation()`: marks the spans of a block with the conversation; it opens no span."""

from contextvars import ContextVar, Token
from types import TracebackType
from typing import Self

from ctxflow_semconv import CONVERSATION_ID, END_USER_ID
from opentelemetry import baggage, context
from opentelemetry.context import Context

from ctxflow_otel._scope import AsyncScope, mark_active_span, mark_active_span_error, warn_unmarked
from ctxflow_otel.agent_turn import agent_turn
from ctxflow_otel.identity import (
    _CONVERSATION_CONTEXT_KEY,
    _CONVERSATION_USE_KEY,
    _TITLE_CONTEXT_KEY,
    MAX_VALUE_LENGTH,
    MarkUse,
    block_use,
    local_conversation_marks,
)

__all__ = ["conversation"]

# Token stack per execution context: concurrent tasks each get their own copy, so one
# `conversation` instance can be entered from several tasks without mixing their tokens.
# Each entry: the token, the use of the mark, the turn (if any) and the instance that owns it.
_Entry = tuple[Token[Context], MarkUse, agent_turn | None, object]
_entries: ContextVar[tuple[_Entry, ...]] = ContextVar("ctxflow_conversation_entries")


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
    """Context manager: marks the active span and the spans started in the block with the
    conversation. No span is opened.

    The marks are `ctxflow.conversation.id` and, when passed, `ctxflow.end_user.id` and
    `ctxflow.conversation.title`; `IdentityProcessor` copies them to every span that starts inside,
    and they are written on the span that is active at entry, unless that span already belongs to
    another conversation (first mark wins). A block that marks no span at all logs one warning.
    A turn opened there starts a trace when no span is active. An exception propagates unchanged;
    if a span is active, it is recorded on it. Works with `with` and `async with`.

    With `turn="<agent>"` the block also opens the turn: the span `invoke_agent <agent>`, as
    `agent_turn(<agent>)` does inside this conversation (it carries the marks, and an exception is
    recorded on it). `set_input` and `set_output` then set its content. The turn span is the
    mark, so the block never warns.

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
        turn: str | None = None,
        propagate: bool = False,
    ) -> None:
        if turn is not None and not isinstance(turn, str):
            raise TypeError("turn must be text")
        self._turn = _check("turn", turn) if turn is not None else None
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

    def _context(self, use: MarkUse) -> Context:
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
        ctx = context.set_value(_CONVERSATION_USE_KEY, use, ctx)
        return context.set_value(_TITLE_CONTEXT_KEY, title, ctx)

    def __enter__(self) -> Self:
        """Mark the active span and make the marks current."""
        current = context.get_current()
        outer_id = self._outer(current)[0]
        local = context.get_value(_CONVERSATION_CONTEXT_KEY, current)
        local_id = local.get(CONVERSATION_ID) if isinstance(local, dict) else None
        use = block_use(
            _CONVERSATION_USE_KEY, _text(local_id), self._values[CONVERSATION_ID], current
        )
        ctx = self._context(use)
        if mark_active_span(
            CONVERSATION_ID, self._values[CONVERSATION_ID], local_conversation_marks(ctx), outer_id
        ):
            use.used = True
        token = context.attach(ctx)
        turn = None
        if self._turn is not None:
            turn = agent_turn(self._turn)
            try:
                turn.__enter__()
            except BaseException:
                context.detach(token)
                raise
        _entries.set((*_entries.get(()), (token, use, turn, self)))
        return self

    def set_input(self, text: str) -> None:
        """Set `input.value` of the turn (`turn=` only); see `agent_turn.set_input`."""
        self._block_turn().set_input(text)

    def set_output(self, text: str) -> None:
        """Set `output.value` of the turn (`turn=` only); see `agent_turn.set_output`."""
        self._block_turn().set_output(text)

    def _block_turn(self) -> agent_turn:
        """The turn of the innermost open block of this instance."""
        for _, _, turn, owner in reversed(_entries.get()):
            if owner is self and turn is not None:
                return turn
        raise RuntimeError("the conversation has no turn: pass turn= and call it in the block")

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Restore the previous context; record an exception on the active span, if any."""
        *rest, (token, use, turn, _) = _entries.get()
        _entries.set(tuple(rest))
        if turn is not None:
            turn.__exit__(kind, exc, trace_back)
        context.detach(token)
        if not use.used:
            warn_unmarked("conversation")
        if exc is not None:
            mark_active_span_error(exc, {CONVERSATION_ID: self._values[CONVERSATION_ID]})
