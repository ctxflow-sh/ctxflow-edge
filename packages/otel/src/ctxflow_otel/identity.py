"""Copy identity keys from the current baggage to every span at start."""

import logging
import threading

from ctxflow_semconv import BAGGAGE_KEYS, CONVERSATION_ID, CONVERSATION_TITLE, END_USER_ID
from opentelemetry import baggage, context
from opentelemetry.context import Context
from opentelemetry.sdk.trace import Span, SpanProcessor
from opentelemetry.util.types import AttributeValue

__all__ = ["IDENTITY_STRING_KEYS", "IdentityProcessor", "current_pipeline_id"]

_log = logging.getLogger(__name__)

# Baggage key == span attribute key (same constants on the wire).
IDENTITY_STRING_KEYS: tuple[str, ...] = (CONVERSATION_ID, END_USER_ID)

MAX_VALUE_LENGTH = 256
# Process-local context key of the conversation title. It is NOT baggage: baggage travels to other
# services, and a title may name a person.
_TITLE_CONTEXT_KEY: str = context.create_key(CONVERSATION_TITLE)
# Process-local context key of the enclosing `pipeline()` block: `(id, name, parent_id)`. It is set
# whether or not the pipeline goes to the baggage, so the parent of a nested pipeline and the id on
# `ingest_span` / `data_write_span` do not depend on the baggage.
_PIPELINE_CONTEXT_KEY: str = context.create_key("ctxflow.pipeline")


def current_pipeline_id() -> str | None:
    """The id of the enclosing `pipeline()` block of this process, or `None` outside one."""
    value = context.get_value(_PIPELINE_CONTEXT_KEY)
    if isinstance(value, tuple) and value and isinstance(value[0], str):
        return value[0]
    return None


def _clean_title(value: object) -> str | None:
    """`value` trimmed, if it is a string of 1 to 256 characters once trimmed, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and len(text) <= MAX_VALUE_LENGTH else None


class IdentityProcessor(SpanProcessor):
    """On span start, set every key of `BAGGAGE_KEYS` (`ctxflow.conversation.id`,
    `ctxflow.end_user.id` and the `ctxflow.pipeline.*` keys) from baggage. String values longer
    than 256 characters are skipped, with a warning logged once per key.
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
        for key in BAGGAGE_KEYS:
            value = baggage.get_baggage(key, parent_context)
            if value is None:
                continue
            text = str(value)
            if len(text) > MAX_VALUE_LENGTH:
                self._warn_once(key, text, f"longer than {MAX_VALUE_LENGTH} characters")
            else:
                attributes[key] = text
        raw_title = context.get_value(_TITLE_CONTEXT_KEY, parent_context)
        if raw_title is not None:
            title = _clean_title(raw_title)
            if title is not None:
                attributes[CONVERSATION_TITLE] = title
            else:
                size = len(raw_title) if isinstance(raw_title, str) else type(raw_title).__name__
                self._warn_once(CONVERSATION_TITLE, f"<{size} characters>", "not valid text")
        # A key the span has at start (the mark of a wrapper) is never overwritten by the baggage.
        present = getattr(span, "attributes", None) or {}
        span.set_attributes({k: v for k, v in attributes.items() if k not in present})
