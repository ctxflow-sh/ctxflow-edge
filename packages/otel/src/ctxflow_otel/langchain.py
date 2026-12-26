"""LangChain and LangGraph: a run of an agent or of a graph over messages is one agent turn.

Needs the `[langchain]` extra (the OpenInference LangChain instrumentor). `ctxflow-instrument`
activates the instrumentor through its own entry point; after `init()` or `attach()` call
`instrument_langchain()`.

The **root run** is an OpenInference LangChain span whose parent is not one. `RootRunProcessor`
marks it with `ctxflow.agent.name` at start, when nothing else is known about it. At export,
`root_run_attributes` completes the turn if the run has `messages`, or removes the mark.
The messages are read with the converters of `langchain_core`.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from ctxflow_semconv import AGENT_NAME, AGENT_OPERATION, AgentOperation
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.util.types import AnyValue

from ctxflow_otel.instrumentors import is_disabled, library_installed

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage

__all__ = ["RootRunProcessor", "instrument_langchain", "root_run_attributes"]

_log = logging.getLogger(__name__)
_NAME: Final = "langchain"  # the entry point name of the OpenInference instrumentor
_SCOPE: Final = "openinference.instrumentation.langchain"
_KIND: Final = "openinference.span.kind"
_PLAIN_TEXT: Final = "text/plain"
_UNREADABLE: Final = "the messages of a LangChain run could not be read"
_FAILED: Final = "a LangChain run could not be made an agent turn"
_warned: Final = {_UNREADABLE: threading.Event(), _FAILED: threading.Event()}


def instrument_langchain() -> bool:
    """Activate the OpenInference LangChain instrumentor. Idempotent.

    Returns False (and does nothing) if `langchain-core` or the instrumentor is not installed or
    if `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` names `langchain`. If it already runs, its
    configuration is kept.
    """
    if is_disabled(_NAME) or not library_installed("langchain_core"):
        return False
    try:
        from openinference.instrumentation.langchain import (  # noqa: PLC0415
            LangChainInstrumentor,
        )
    except ImportError:
        _log.info('LangChain spans need the extra: pip install "ctxflow-otel[langchain]"')
        return False
    instrumentor = LangChainInstrumentor()
    if not instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.instrument()
    return True


def _warn_once(what: str, exc: Exception) -> None:
    if not _warned[what].is_set():
        _warned[what].set()
        _log.warning("%s (%s, logged once)", what, type(exc).__name__)


def _is_langchain(span: object) -> bool:
    scope = getattr(span, "instrumentation_scope", None)
    return getattr(scope, "name", None) == _SCOPE


class RootRunProcessor(SpanProcessor):
    """Sets `ctxflow.agent.name` (the run name) on the span of a LangChain root run."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """Mark `span` if it is a LangChain span and its parent is not one."""
        try:
            if _is_langchain(span) and not _is_langchain(trace.get_current_span(parent_context)):
                span.set_attribute(AGENT_NAME, span.name)
        except Exception as exc:
            _warn_once(_FAILED, exc)


def _messages(value: object) -> list[object] | None:
    """The `messages` of an `input.value` / `output.value` as a list, None if it has none."""
    if not isinstance(value, str):
        return None
    try:
        data: object = json.loads(value)
    except ValueError:
        return None
    found = data.get("messages") if isinstance(data, dict) else None
    if found is None or isinstance(found, list):
        return found
    return [found]


def _read(items: list[object]) -> list[BaseMessage]:
    """The messages of a list, in the serialized form or in any form a graph accepts."""
    from langchain_core.messages import convert_to_messages, messages_from_dict  # noqa: PLC0415

    messages: list[BaseMessage] = []
    for item in items:
        if isinstance(item, dict) and "data" in item:
            messages += messages_from_dict([item])
        else:
            messages += convert_to_messages([item])  # type: ignore[list-item]
    return messages


def _question(items: list[object]) -> str | None:
    """The text of the last human message that has text."""
    from langchain_core.messages import HumanMessage  # noqa: PLC0415

    for message in reversed(_read(items)):
        if isinstance(message, HumanMessage) and message.text:
            return str(message.text)
    return None


def _answer(items: list[object], question: str | None) -> str | None:
    """The text of the last AI message with text after `question`, so that a turn with no answer
    does not take the one of an earlier turn that the state still holds."""
    from langchain_core.messages import AIMessage, HumanMessage  # noqa: PLC0415

    for message in reversed(_read(items)):
        if isinstance(message, AIMessage) and message.text:
            return str(message.text)
        if isinstance(message, HumanMessage) and str(message.text) == question:
            return None
    return None


def _write(attributes: dict[str, AnyValue], side: str, text: str | None) -> None:
    """Make `text` the only text of `side` ("input" or "output"); None leaves the side empty."""
    # OpenInference's message list of the run holds only its first message, and ctxflow reads it
    # before the `.value`.
    for key in [key for key in attributes if key.startswith(f"llm.{side}_messages.")]:
        del attributes[key]
    if text is None:
        attributes.pop(f"{side}.value", None)
        attributes.pop(f"{side}.mime_type", None)
    else:
        attributes[f"{side}.value"] = text
        attributes[f"{side}.mime_type"] = _PLAIN_TEXT


def _complete(attributes: dict[str, AnyValue]) -> None:
    """Add the turn to the marked `attributes` of a run; drop the mark if it has no messages."""
    asked = _messages(attributes.get("input.value"))
    answered = _messages(attributes.get("output.value"))
    # A bare model call is a root run with `messages` (a batch), but it is not a turn.
    if (asked is None and answered is None) or attributes.get(_KIND) == "LLM":
        del attributes[AGENT_NAME]
        return
    attributes[AGENT_OPERATION] = AgentOperation.INVOKE.value
    question: str | None = None
    if asked is not None:
        try:
            question = _question(asked)
        except Exception as exc:
            _warn_once(_UNREADABLE, exc)
        # With no question (a resumed run), the input stays as it was.
        if question is not None:
            _write(attributes, "input", question)
    if answered is not None:
        try:
            _write(attributes, "output", _answer(answered, question))
        except Exception as exc:
            _warn_once(_UNREADABLE, exc)


def root_run_attributes(span: ReadableSpan) -> Mapping[str, AnyValue] | None:
    """The attributes to export for a marked root run, None for any other span.

    Never raises: if the run cannot be completed, the mark is removed and a warning is logged once.
    """
    raw = span.attributes or {}
    if AGENT_NAME not in raw or not _is_langchain(span):
        return None
    attributes: dict[str, AnyValue] = dict(raw)
    try:
        _complete(attributes)
    except Exception as exc:
        _warn_once(_FAILED, exc)
        attributes = {key: value for key, value in raw.items() if key != AGENT_NAME}
    return attributes
