"""What the values Haystack hands to the tracer become on a span.

The callers give the content switch: structure (model, tokens, names, ids) is always written,
text only with `content`.
"""

from __future__ import annotations

from ctxflow_semconv import (
    LLM_MODEL,
    LLM_OPERATION,
    LLM_TOKENS_CACHE_READ,
    LLM_TOKENS_INPUT,
    LLM_TOKENS_OUTPUT,
    LLM_TOKENS_REASONING,
    LlmOperation,
)
from haystack.dataclasses import ChatMessage, ChatRole, TextContent
from haystack.tracing.utils import coerce_tag_value
from opentelemetry.trace import Span

__all__ = ["INPUT_VALUE", "OUTPUT_VALUE", "last_text", "text_of", "write_model_call"]

# OpenInference content keys.
INPUT_VALUE = "input.value"
OUTPUT_VALUE = "output.value"

# Token key -> where providers report it in `usage`: (container or None for the top level, key).
_TOKENS: tuple[tuple[str, tuple[tuple[str | None, str], ...]], ...] = (
    (LLM_TOKENS_INPUT, ((None, "prompt_tokens"), (None, "input_tokens"))),
    (LLM_TOKENS_OUTPUT, ((None, "completion_tokens"), (None, "output_tokens"))),
    (
        LLM_TOKENS_CACHE_READ,
        (
            ("prompt_tokens_details", "cached_tokens"),
            ("input_tokens_details", "cached_tokens"),
            (None, "cache_read_input_tokens"),
        ),
    ),
    (
        LLM_TOKENS_REASONING,
        (
            ("completion_tokens_details", "reasoning_tokens"),
            ("output_tokens_details", "reasoning_tokens"),
            (None, "reasoning_tokens"),
        ),
    ),
)


def text_of(value: object) -> str:
    """`value` as span text: a string as it is, content parts as their text, else JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(hasattr(part, "to_dict") for part in value):
        # Content parts of a tool result: images and files stay out, they are bulk.
        return "\n".join(part.text for part in value if isinstance(part, TextContent))
    return str(coerce_tag_value(value))


def last_text(messages: object, role: ChatRole) -> str | None:
    """The text of the last message of `role` that has one."""
    for message in reversed(_messages(messages)):
        if message.is_from(role) and message.text:
            return message.text
    return None


def _messages(value: object) -> list[ChatMessage]:
    """The chat messages in `value`: a list of them, or a prompt as one user message."""
    if isinstance(value, str):
        return [ChatMessage.from_user(value)]
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, ChatMessage)]


def write_model_call(span: Span, side: str, value: object, content: bool) -> list[ChatMessage]:
    """Write one side (`input` or `output`) of a model call; returns its messages."""
    if not isinstance(value, dict):
        return []
    if side == "input":
        messages = _messages(value.get("messages", value.get("prompt")))
        _write_messages(span, side, messages, content)
        return messages
    replies = value.get("replies")
    messages = _messages(replies)
    meta: object = messages[0].meta if messages else None
    if not messages and isinstance(replies, list) and replies and isinstance(replies[0], str):
        # A text generator: plain strings, with the metadata next to them.
        span.set_attribute(LLM_OPERATION, LlmOperation.TEXT_COMPLETION.value)
        messages = [ChatMessage.from_assistant(r) for r in replies if isinstance(r, str)]
        metas = value.get("meta")
        meta = metas[0] if isinstance(metas, list) and metas else None
    _write_messages(span, side, messages, content)
    _write_meta(span, meta)
    return messages


def _write_messages(span: Span, side: str, messages: list[ChatMessage], content: bool) -> None:
    for index, message in enumerate(messages):
        prefix = f"llm.{side}_messages.{index}.message."
        span.set_attribute(prefix + "role", message.role.value)
        results = message.tool_call_results
        if results and results[0].origin.id:
            span.set_attribute(prefix + "tool_call_id", results[0].origin.id)
        if content:
            text = "\n".join([*message.texts, *(text_of(r.result) for r in results)])
            if text:
                span.set_attribute(prefix + "content", text)
        for position, call in enumerate(message.tool_calls):
            key = f"{prefix}tool_calls.{position}.tool_call."
            span.set_attribute(key + "function.name", call.tool_name)
            if call.id:
                span.set_attribute(key + "id", call.id)
            if content:
                span.set_attribute(key + "function.arguments", text_of(call.arguments))


def _write_meta(span: Span, meta: object) -> None:
    """The model and the token counts, as the provider reported them."""
    if not isinstance(meta, dict):
        return
    model = meta.get("model")
    if isinstance(model, str) and model:
        span.set_attribute(LLM_MODEL, model)
    usage = meta.get("usage")
    if not isinstance(usage, dict):
        return
    for attribute, places in _TOKENS:
        for container, key in places:
            source = usage if container is None else usage.get(container)
            count = source.get(key) if isinstance(source, dict) else None
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                span.set_attribute(attribute, count)
                break
