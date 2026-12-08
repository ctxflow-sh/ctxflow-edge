"""Copy identity keys from the current baggage to every span at start."""

import logging
import re
import threading

from ctxflow_semconv import (
    BAGGAGE_KEYS,
    CONVERSATION_TITLE,
    GEN_AI_CONVERSATION_ID,
    SESSION_ID,
    TURN,
    USER_ID,
)
from opentelemetry import baggage, context
from opentelemetry.context import Context
from opentelemetry.sdk.trace import Span, SpanProcessor
from opentelemetry.util.types import AttributeValue

__all__ = ["IDENTITY_STRING_KEYS", "IdentityProcessor", "current_pipeline_id"]

_log = logging.getLogger(__name__)

# Baggage key == span attribute key (same constants on the wire).
IDENTITY_STRING_KEYS: tuple[str, ...] = (SESSION_ID, GEN_AI_CONVERSATION_ID, USER_ID)
# Every baggage key of the registry that is copied as text: the identity keys and the pipeline keys.
_STRING_KEYS: tuple[str, ...] = tuple(key for key in BAGGAGE_KEYS if key != TURN)

MAX_VALUE_LENGTH = 256
# Process-local context key of the conversation title. It is NOT baggage: baggage travels to other
# services, and a title may name a person.
_TITLE_CONTEXT_KEY: str = context.create_key(CONVERSATION_TITLE)
# Process-local context key of the enclosing `pipeline()` block: `(id, name, parent_id)`. It is set
# whether or not the pipeline goes to the baggage, so the parent of a nested pipeline and the id on
# `ingest_span` / `data_write_span` do not depend on the baggage.
_PIPELINE_CONTEXT_KEY: str = context.create_key("ctxflow.pipeline")
_INT64_MAX = 2**63 - 1
_DIGITS = re.compile(r"[0-9]+")


def current_pipeline_id() -> str | None:
    """The id of the enclosing `pipeline()` block of this process, or `None` outside one."""
    value = context.get_value(_PIPELINE_CONTEXT_KEY)
    if isinstance(value, tuple) and value and isinstance(value[0], str):
        return value[0]
    return None


def _as_turn(value: object) -> int | None:
    """Return `value` as a non-negative int64 if it is a real int or a digit string, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and len(value) <= MAX_VALUE_LENGTH and _DIGITS.fullmatch(value):
        n = int(value)
    else:
        return None
    return n if 0 <= n <= _INT64_MAX else None


def _clean_title(value: object) -> str | None:
    """`value` trimmed, if it is a string of 1 to 256 characters once trimmed, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and len(text) <= MAX_VALUE_LENGTH else None


class IdentityProcessor(SpanProcessor):
    """On span start, set every key of `BAGGAGE_KEYS` (`session.id`, `gen_ai.conversation.id`,
    `user.id`, `ctxflow.turn` and the `ctxflow.pipeline.*` keys) from baggage. `ctxflow.turn` is
    an `int` in [0, 2**63-1]; string values longer than
    256 characters and invalid turns are skipped, with a warning logged once per key.
    `ctxflow.conversation.title` is copied from the process-local context key that
    `conversation(title=...)` sets (never from baggage); an invalid value is skipped the same way.

    Trust boundary: the values come from incoming baggage, so they are only as trustworthy
    as the caller that sent them.
    """

    def __init__(self) -> None:
        self._warned: set[str] = set()
        self._lock = threading.Lock()

    def _warn_once(self, key: str, value: object, reason: str) -> None:
        with self._lock:
            if key in self._warned:
                return
            self._warned.add(key)
        _log.warning("Ignoring %s=%.64r: %s", key, value, reason)

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        attributes: dict[str, AttributeValue] = {}
        for key in _STRING_KEYS:
            value = baggage.get_baggage(key, parent_context)
            if value is None:
                continue
            text = str(value)
            if len(text) > MAX_VALUE_LENGTH:
                self._warn_once(key, text, f"longer than {MAX_VALUE_LENGTH} characters")
            else:
                attributes[key] = text
        raw_turn = baggage.get_baggage(TURN, parent_context)
        if raw_turn is not None:
            turn = _as_turn(raw_turn)
            if turn is not None:
                attributes[TURN] = turn
            else:
                self._warn_once(TURN, raw_turn, "not an integer in [0, 2**63-1]")
        raw_title = context.get_value(_TITLE_CONTEXT_KEY, parent_context)
        if raw_title is not None:
            title = _clean_title(raw_title)
            if title is not None:
                attributes[CONVERSATION_TITLE] = title
            else:
                size = len(raw_title) if isinstance(raw_title, str) else type(raw_title).__name__
                self._warn_once(CONVERSATION_TITLE, f"<{size} characters>", "not valid text")
        span.set_attributes(attributes)
