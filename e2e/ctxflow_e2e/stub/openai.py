"""The OpenAI API: chat completions (also streamed), Responses, embeddings and models.

A script entry is keyed by the model of the request:
`{"text": str, "tool_calls": [{"name": str, "arguments": object}], "usage": {"prompt_tokens": int,
"completion_tokens": int}, "status": int}`. A request whose last message is a tool result gets the
entry `"<model>+tool_result"` when the script has it, so a tool round trip needs no state.
Embedding entries may set `"dimensions"` (default 8).
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from collections.abc import Mapping
from dataclasses import dataclass

from ctxflow_e2e.jsonutil import JsonObject, JsonValue, arr, integer, obj, text
from ctxflow_e2e.stub.http import Reply, Request

CREATED = 1767225600  # a fixed timestamp keeps every answer deterministic
DEFAULT_USAGE = (10, 5)
DEFAULT_DIMENSIONS = 8


@dataclass(frozen=True)
class ToolCall:
    """A tool call of a scripted answer."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Canned:
    """A scripted answer, parsed."""

    text: str | None
    tool_calls: tuple[ToolCall, ...]
    prompt_tokens: int
    completion_tokens: int
    dimensions: int


def error(status: int, message: str, code: str) -> Reply:
    """An OpenAI-shaped error answer."""
    body: JsonValue = {"error": {"message": message, "type": "invalid_request_error", "code": code}}
    return Reply(status, body)


def parse_canned(entry: JsonObject) -> Canned:
    """Read a script entry."""
    calls = tuple(
        ToolCall(
            f"call_e2e_{i}",
            text(obj(c, "tool call")["name"], "tool call name"),
            json.dumps(obj(c)["arguments"]),
        )
        for i, c in enumerate(arr(entry.get("tool_calls", []), "tool_calls"))
    )
    usage = obj(entry.get("usage", {}), "usage")
    answer = entry.get("text")
    return Canned(
        text=text(answer, "text") if answer is not None else None,
        tool_calls=calls,
        prompt_tokens=integer(usage.get("prompt_tokens", DEFAULT_USAGE[0]), "prompt_tokens"),
        completion_tokens=integer(
            usage.get("completion_tokens", DEFAULT_USAGE[1]), "completion_tokens"
        ),
        dimensions=integer(entry.get("dimensions", DEFAULT_DIMENSIONS), "dimensions"),
    )


def after_tool_result(body: JsonObject) -> bool:
    """Whether the request ends with a tool result (chat messages or Responses input)."""
    messages = body.get("messages")
    if isinstance(messages, list) and messages:
        return obj(messages[-1]).get("role") == "tool"
    items = body.get("input")
    if isinstance(items, list) and items:
        last = items[-1]
        return isinstance(last, dict) and last.get("type") == "function_call_output"
    return False


def sse(events: list[tuple[str | None, JsonValue]], done: bool = False) -> Reply:
    """A stream reply; each event's data is its JSON. `done` ends it with `data: [DONE]`."""
    encoded = tuple((name, json.dumps(data)) for name, data in events)
    return Reply(events=(*encoded, (None, "[DONE]")) if done else encoded)


def words(value: str) -> list[str]:
    """The text in pieces that join back to it (a space stays with the word before it)."""
    parts = value.split(" ")
    return [p + " " for p in parts[:-1]] + [parts[-1]]


class OpenAI:
    """The OpenAI provider of the stub."""

    def handle(self, request: Request, script: Mapping[str, JsonValue]) -> Reply:
        """Route one request by method and path."""
        if request.method == "GET" and request.path == "/models":
            data: list[JsonValue] = [self._model(m) for m in script]
            return Reply(body={"object": "list", "data": data})
        if request.method == "GET" and request.path.startswith("/models/"):
            name = request.path.removeprefix("/models/")
            return Reply(body=self._model(name)) if name in script else self._unknown(name)
        if request.method != "POST":
            return error(404, f"unknown route {request.path}", "not_found")
        model = request.body.get("model")
        if not isinstance(model, str) or model not in script:
            return self._unknown(str(model))
        key = f"{model}+tool_result"
        entry = script[key] if after_tool_result(request.body) and key in script else script[model]
        canned_json = obj(entry, f"script.openai[{model}]")
        status = integer(canned_json.get("status", 200), "status")
        if status != 200:
            return error(status, "scripted error", "scripted_error")
        canned = parse_canned(canned_json)
        if request.path == "/chat/completions":
            return self._chat(request.body, model, canned)
        if request.path == "/responses":
            return self._responses(request.body, model, canned)
        if request.path == "/embeddings":
            return self._embeddings(request.body, model, canned)
        return error(404, f"unknown route {request.path}", "not_found")

    @staticmethod
    def _model(name: str) -> JsonValue:
        """A model object."""
        return {"id": name, "object": "model", "created": CREATED, "owned_by": "e2e-stub"}

    @staticmethod
    def _unknown(name: str) -> Reply:
        """The answer for a model the script does not know."""
        return error(404, f"The model `{name}` does not exist", "model_not_found")

    def _chat(self, body: JsonObject, model: str, canned: Canned) -> Reply:
        """A chat completion, streamed or not."""
        finish = "tool_calls" if canned.tool_calls else "stop"
        usage: JsonValue = {
            "prompt_tokens": canned.prompt_tokens,
            "completion_tokens": canned.completion_tokens,
            "total_tokens": canned.prompt_tokens + canned.completion_tokens,
        }
        if body.get("stream") is not True:
            message: JsonObject = {"role": "assistant", "content": canned.text}
            if canned.tool_calls:
                message["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": c.arguments},
                    }
                    for c in canned.tool_calls
                ]
            return Reply(
                body={
                    "id": "chatcmpl-e2e",
                    "object": "chat.completion",
                    "created": CREATED,
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                }
            )

        def chunk(delta: JsonObject, reason: str | None = None) -> tuple[str | None, JsonValue]:
            return None, {
                "id": "chatcmpl-e2e",
                "object": "chat.completion.chunk",
                "created": CREATED,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            }

        events = [chunk({"role": "assistant", "content": ""})]
        if canned.text:
            events += [chunk({"content": piece}) for piece in words(canned.text)]
        for i, call in enumerate(canned.tool_calls):
            head: JsonObject = {"index": i, "id": call.id, "type": "function"}
            head["function"] = {"name": call.name, "arguments": ""}
            events.append(chunk({"tool_calls": [head]}))
            events.append(
                chunk({"tool_calls": [{"index": i, "function": {"arguments": call.arguments}}]})
            )
        events.append(chunk({}, finish))
        options = body.get("stream_options")
        if isinstance(options, dict) and options.get("include_usage") is True:
            events.append(
                (
                    None,
                    {
                        "id": "chatcmpl-e2e",
                        "object": "chat.completion.chunk",
                        "created": CREATED,
                        "model": model,
                        "choices": [],
                        "usage": usage,
                    },
                )
            )
        return sse(events, done=True)

    def _responses(self, body: JsonObject, model: str, canned: Canned) -> Reply:
        """A Responses API answer, streamed or not."""
        output: list[JsonValue] = []
        if canned.text is not None:
            output.append(
                {
                    "type": "message",
                    "id": "msg_e2e",
                    "status": "completed",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": canned.text, "annotations": []}],
                }
            )
        output += [
            {
                "type": "function_call",
                "id": f"fc_e2e_{i}",
                "call_id": c.id,
                "name": c.name,
                "arguments": c.arguments,
                "status": "completed",
            }
            for i, c in enumerate(canned.tool_calls)
        ]
        usage: JsonValue = {
            "input_tokens": canned.prompt_tokens,
            "output_tokens": canned.completion_tokens,
            "total_tokens": canned.prompt_tokens + canned.completion_tokens,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }

        def response(status: str, items: list[JsonValue]) -> JsonValue:
            return {
                "id": "resp_e2e",
                "object": "response",
                "created_at": CREATED,
                "status": status,
                "model": model,
                "output": items,
                "usage": usage if status == "completed" else None,
                "error": None,
                "incomplete_details": None,
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
            }

        if body.get("stream") is not True:
            return Reply(body=response("completed", output))
        events: list[tuple[str | None, JsonValue]] = [
            (
                "response.created",
                {"type": "response.created", "response": response("in_progress", [])},
            )
        ]
        for index, item in enumerate(output):
            events.append(
                (
                    "response.output_item.added",
                    {"type": "response.output_item.added", "output_index": index, "item": item},
                )
            )
            events += self._item_events(index, obj(item))
            events.append(
                (
                    "response.output_item.done",
                    {"type": "response.output_item.done", "output_index": index, "item": item},
                )
            )
        events.append(
            (
                "response.completed",
                {"type": "response.completed", "response": response("completed", output)},
            )
        )
        numbered: list[tuple[str | None, JsonValue]] = [
            (name, {**obj(data), "sequence_number": n}) for n, (name, data) in enumerate(events)
        ]
        return sse(numbered)

    @staticmethod
    def _item_events(index: int, item: JsonObject) -> list[tuple[str | None, JsonValue]]:
        """The delta and done events of one output item."""
        if item.get("type") == "function_call":
            args = text(item["arguments"], "arguments")
            base: JsonObject = {"output_index": index, "item_id": item["id"]}
            return [
                (
                    "response.function_call_arguments.delta",
                    {"type": "response.function_call_arguments.delta", **base, "delta": args},
                ),
                (
                    "response.function_call_arguments.done",
                    {"type": "response.function_call_arguments.done", **base, "arguments": args},
                ),
            ]
        content = obj(arr(item["content"])[0])
        value = text(content["text"], "text")
        base = {"output_index": index, "item_id": item["id"], "content_index": 0}
        events: list[tuple[str | None, JsonValue]] = [
            (
                "response.content_part.added",
                {
                    "type": "response.content_part.added",
                    **base,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                },
            )
        ]
        events += [
            (
                "response.output_text.delta",
                {"type": "response.output_text.delta", **base, "delta": piece},
            )
            for piece in words(value)
        ]
        events.append(
            (
                "response.output_text.done",
                {"type": "response.output_text.done", **base, "text": value},
            )
        )
        events.append(
            (
                "response.content_part.done",
                {"type": "response.content_part.done", **base, "part": content},
            )
        )
        return events

    @staticmethod
    def _embeddings(body: JsonObject, model: str, canned: Canned) -> Reply:
        """One deterministic unit-range vector per input string."""
        raw = body.get("input")
        inputs = [raw] if isinstance(raw, str) else arr(raw, "input")
        size = integer(body.get("dimensions", canned.dimensions), "dimensions")
        data: list[JsonValue] = []
        for index, item in enumerate(inputs):
            digest = hashlib.sha256(json.dumps(item).encode()).digest()
            values = [digest[i % len(digest)] / 255 for i in range(size)]
            vector: JsonValue
            if body.get("encoding_format") == "base64":
                vector = base64.b64encode(struct.pack(f"<{size}f", *values)).decode()
            else:
                vector = list(values)
            data.append({"object": "embedding", "index": index, "embedding": vector})
        tokens = sum(len(str(i).split()) for i in inputs)
        return Reply(
            body={
                "object": "list",
                "data": data,
                "model": model,
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            }
        )
