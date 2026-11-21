"""Copy identity keys from the current baggage to every span at start."""

import logging

from ctxflow_semconv import GEN_AI_CONVERSATION_ID, SESSION_ID, TURN, USER_ID
from opentelemetry import baggage
from opentelemetry.context import Context
from opentelemetry.sdk.trace import Span, SpanProcessor
from opentelemetry.util.types import AttributeValue

__all__ = ["IDENTITY_STRING_KEYS", "IdentityProcessor"]

_log = logging.getLogger(__name__)

# Baggage key == span attribute key (same constants as the spike used on the wire).
IDENTITY_STRING_KEYS: tuple[str, ...] = (SESSION_ID, GEN_AI_CONVERSATION_ID, USER_ID)


def _as_int(value: object) -> int | None:
    """Return `value` as an int if it is int-like (int or integer string), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


class IdentityProcessor(SpanProcessor):
    """On span start, set `session.id`, `gen_ai.conversation.id`, `user.id` and `ctxflow.turn`
    from baggage. `ctxflow.turn` is written as `int`; a non-integer value is skipped with a
    warning logged once.
    """

    def __init__(self) -> None:
        self._warned_turn = False

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        attributes: dict[str, AttributeValue] = {}
        for key in IDENTITY_STRING_KEYS:
            value = baggage.get_baggage(key, parent_context)
            if value is not None:
                attributes[key] = str(value)
        raw_turn = baggage.get_baggage(TURN, parent_context)
        if raw_turn is not None:
            turn = _as_int(raw_turn)
            if turn is not None:
                attributes[TURN] = turn
            elif not self._warned_turn:
                self._warned_turn = True
                _log.warning("Ignoring baggage %s=%r: not an integer", TURN, raw_turn)
        span.set_attributes(attributes)
