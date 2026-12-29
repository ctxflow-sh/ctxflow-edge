"""LangChain and LangGraph: a run of an agent or of a graph over messages is one agent turn.

Needs the `[langchain]` extra (the OpenInference LangChain instrumentor). `ctxflow-instrument`
activates the instrumentor through its own entry point; after `init()` or `attach()` call
`instrument_langchain()`.

The **root run** is an OpenInference LangChain span whose parent is not one. `RootRunProcessor`
marks it at start, when nothing else is known about it. At export `root_run_attributes` removes
the mark and, for an agent or a graph over `messages`, adds the turn. The LangGraph `metadata` of
the run tells a graph from a chain, a model or a tool. The messages are read with the converters
of `langchain_core`.

An agent with `response_format` can answer with no AI text. The `structured_response` of its state
is then the answer, but the checkpoint keeps it for later turns, so `RootRunProcessor` also reads
the output of each `model` node of the run and marks the root run that produced one.

One inner span changes too: the output of a failed model call can be empty (no text, no tool
calls, no content). `failed_call_attributes` removes it, so that it is not read as the answer of
the turn.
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
from opentelemetry.trace import StatusCode
from opentelemetry.util.types import AnyValue

from ctxflow_otel.instrumentors import is_disabled, library_installed

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage

__all__ = [
    "RootRunProcessor",
    "failed_call_attributes",
    "instrument_langchain",
    "root_run_attributes",
]

_log = logging.getLogger(__name__)
_NAME: Final = "langchain"  # the entry point name of the OpenInference instrumentor
_SCOPE: Final = "openinference.instrumentation.langchain"
_ROOT_RUN: Final = "ctxflow_otel.root_run"  # the mark, removed at export
# Set on a root run whose own model call produced a structured response; removed at export.
_STRUCTURED: Final = "ctxflow_otel.structured_response"
_MODEL_NODE: Final = "model"  # the node of `create_agent` that calls the model
# `ls_integration` of the run metadata, as graph runs have it; the last two are agents.
_AGENTS: Final = ("langchain_create_agent", "deepagents")
_GRAPHS: Final = ("langgraph", *_AGENTS)
_PLAIN_TEXT: Final = "text/plain"
_JSON: Final = "application/json"
# Where a serialized message has its tool calls (and `additional_kwargs`, for the older form).
_CALL_KEYS: Final = ("tool_calls", "invalid_tool_calls", "tool_call_chunks")
# The fields of a LangGraph `Command`, in the order OpenInference writes them.
_COMMAND_KEYS: Final = ("graph", "update", "resume", "goto")
_UNREADABLE: Final = "the messages of a LangChain run could not be read"
_FAILED: Final = "a LangChain run could not be made an agent turn"
_UNCHECKED: Final = "the output of a LangChain model call could not be checked"
_warned: Final = {what: threading.Event() for what in (_UNREADABLE, _FAILED, _UNCHECKED)}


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


def _produced_structured(value: object) -> bool | None:
    """Whether the output of a `model` node has a structured response; None if it does not say."""
    if not isinstance(value, str) or '"structured_response"' not in value:
        return None
    commands: object = json.loads(value)  # the list of `Command` that the node returns
    produced: bool | None = None
    for command in commands if isinstance(commands, list) else []:
        update = command.get("update") if isinstance(command, dict) else None
        if isinstance(update, dict) and "structured_response" in update:
            produced = update["structured_response"] is not None
    return produced


class RootRunProcessor(SpanProcessor):
    """Marks the span of a LangChain root run, and whether it produced a structured response."""

    def __init__(self) -> None:
        """Start with no open model node."""
        self._roots: dict[int, Span] = {}  # root run by the span id of its open model node

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """Mark `span` if it is a root run; remember the root run of a model node."""
        try:
            if not _is_langchain(span):
                return
            parent = trace.get_current_span(parent_context)
            if not _is_langchain(parent):
                span.set_attribute(_ROOT_RUN, True)
            elif (
                span.name == _MODEL_NODE
                and isinstance(parent, Span)
                and _ROOT_RUN in (parent.attributes or {})
                and span.context is not None
            ):
                self._roots[span.context.span_id] = parent
        except Exception as exc:
            _warn_once(_FAILED, exc)

    def on_end(self, span: ReadableSpan) -> None:
        """Tell the root run what its model node produced."""
        try:
            if span.name != _MODEL_NODE or span.context is None:
                return
            root = self._roots.pop(span.context.span_id, None)
            if root is None:
                return
            produced = _produced_structured((span.attributes or {}).get("output.value"))
            if produced is not None:
                root.set_attribute(_STRUCTURED, produced)
        except Exception as exc:
            _warn_once(_UNREADABLE, exc)


def _json(value: object) -> dict[str, object]:
    """The object in the JSON text `value`, empty if none. `ValueError` for broken JSON."""
    if not isinstance(value, str):
        return {}
    data: object = json.loads(value)
    return data if isinstance(data, dict) else {}


def _metadata(attributes: Mapping[str, AnyValue]) -> dict[str, object]:
    try:
        return _json(attributes.get("metadata"))
    except ValueError:
        return {}


def _messages(attributes: Mapping[str, AnyValue], side: str) -> list[object] | None:
    """The `messages` of a side ("input" or "output") as a list, None if it has none."""
    try:
        found = _json(attributes.get(f"{side}.value")).get("messages")
    except ValueError as exc:
        # A plain text is not JSON; a JSON value that is not, was cut by a length limit.
        if attributes.get(f"{side}.mime_type") == _JSON:
            _warn_once(_UNREADABLE, exc)
        return None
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
        elif isinstance(item, str | list | dict):
            messages += convert_to_messages([item])
        else:
            raise TypeError(f"not a message: {type(item).__name__}")
    return messages


def _text(message: BaseMessage) -> str:
    text = message.text
    # `text` is a method before langchain-core 1.0, a string after it.
    return str(text) if isinstance(text, str) else str(text())


def _answer(items: list[object]) -> str | None:
    """The text of the last AI message with text after the last human message, so that a turn with
    no answer does not take the one of an earlier turn that the state still holds."""
    from langchain_core.messages import AIMessage, HumanMessage  # noqa: PLC0415

    for message in reversed(_read(items)):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, AIMessage) and (text := _text(message)):
            return text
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


def _write_question(attributes: dict[str, AnyValue], items: list[object]) -> None:
    """Make the last human message the input; with none (a resumed run) the input stays."""
    from langchain_core.messages import HumanMessage  # noqa: PLC0415

    for message in reversed(_read(items)):
        if isinstance(message, HumanMessage):
            _write(attributes, "input", _text(message) or None)
            return


def _resume_text(attributes: Mapping[str, AnyValue]) -> str | None:
    """The text a run was resumed with, if its input is a `Command(resume=...)` with a text."""
    if attributes.get("input.mime_type") != _JSON:
        return None
    try:
        command = _json(attributes.get("input.value"))
    except ValueError:  # cut by a length limit
        return None
    # A state that only shares some of these names is not a command.
    if tuple(command) != _COMMAND_KEYS or command["graph"] is not None:
        return None
    resume = command["resume"]
    return resume if isinstance(resume, str) and resume.strip() else None


def _structured_answer(attributes: Mapping[str, AnyValue]) -> str | None:
    """The `structured_response` of the output state as JSON, None if it has none."""
    found = _json(attributes.get("output.value")).get("structured_response")
    return None if found is None else json.dumps(found, ensure_ascii=False)


def _complete(name: str, attributes: dict[str, AnyValue], *, structured: bool) -> None:
    """Add the turn to the `attributes` of a root run, if it is one.

    With `structured`, the run produced a structured response: it is the answer if there is no
    AI text.
    """
    metadata = _metadata(attributes)
    integration = metadata.get("ls_integration")
    if integration not in _GRAPHS:
        return
    asked = _messages(attributes, "input")
    answered = _messages(attributes, "output")
    agent = integration in _AGENTS or "lc_agent_name" in metadata
    if not agent and asked is None and answered is None:
        return
    # What the user set on the span wins.
    attributes.setdefault(AGENT_OPERATION, AgentOperation.INVOKE.value)
    attributes.setdefault(AGENT_NAME, name)
    if (resumed := _resume_text(attributes)) is not None:
        _write(attributes, "input", resumed)
    elif asked is not None:
        try:
            _write_question(attributes, asked)
        except Exception as exc:
            _warn_once(_UNREADABLE, exc)
    if answered is not None:
        try:
            answer = _answer(answered)
            if answer is None and structured:
                answer = _structured_answer(attributes)
            _write(attributes, "output", answer)
        except Exception as exc:
            _warn_once(_UNREADABLE, exc)


def root_run_attributes(span: ReadableSpan) -> Mapping[str, AnyValue] | None:
    """The attributes to export for a marked root run, None for any other span.

    Never raises: if the turn cannot be added, the span keeps what it had and a warning is logged
    once.
    """
    raw = span.attributes or {}
    if _ROOT_RUN not in raw:
        return None
    marks = (_ROOT_RUN, _STRUCTURED)
    attributes: dict[str, AnyValue] = {k: v for k, v in raw.items() if k not in marks}
    try:
        turn = dict(attributes)
        _complete(span.name, turn, structured=raw.get(_STRUCTURED) is True)
    except Exception as exc:
        _warn_once(_FAILED, exc)
        return attributes
    return turn


def _is_empty_block(block: object) -> bool:
    """True for a text block with no text."""
    if isinstance(block, dict):
        return block.get("type") == "text" and block.get("text") == ""
    return block == ""


def _is_empty_generation(generation: object) -> bool:
    """True if a serialized generation has no text, no tool calls and no content. An unknown
    shape is not empty."""
    if not isinstance(generation, dict) or generation.get("text") != "":
        return False
    if "message" not in generation:  # a text completion
        return True
    message = generation["message"]
    kwargs = message.get("kwargs") if isinstance(message, dict) else None
    if not isinstance(kwargs, dict):
        return False
    extra = kwargs.get("additional_kwargs", {})
    if not isinstance(extra, dict):
        return False
    calls = [kwargs.get(key) for key in _CALL_KEYS]
    calls += [extra.get("tool_calls"), extra.get("function_call")]
    content = kwargs.get("content")
    if isinstance(content, list):
        return not any(calls) and all(map(_is_empty_block, content))
    return not any(calls) and content in (None, "")


def _is_empty_result(value: object) -> bool:
    """True if `value` is the JSON of an `LLMResult` where every generation is empty."""
    try:
        result = _json(value)
    except ValueError:  # not JSON, or cut by a length limit
        return False
    batches = result.get("generations")
    if result.get("type") != "LLMResult" or not isinstance(batches, list):
        return False
    return all(
        isinstance(batch, list) and all(map(_is_empty_generation, batch)) for batch in batches
    )


def failed_call_attributes(span: ReadableSpan) -> Mapping[str, AnyValue] | None:
    """The attributes to export for a failed model call with no result, None for any other span.

    The output OpenInference writes for a model call that raised is an `LLMResult` with no
    generation, or with an empty one that holds the error of the provider. Never raises: a span
    that cannot be checked keeps what it had and a warning is logged once.
    """
    try:
        if not _is_langchain(span) or span.status.status_code is not StatusCode.ERROR:
            return None
        raw = span.attributes or {}
        if not _is_empty_result(raw.get("output.value")):
            return None
        attributes = dict(raw)
        _write(attributes, "output", None)
        return attributes
    except Exception as exc:
        _warn_once(_UNCHECKED, exc)
        return None
