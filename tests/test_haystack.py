"""`ctxflow-haystack` on a real Haystack `Agent` and `Pipeline`, with a stub chat generator.

Each case runs in a fresh interpreter (this file run as a script) and reads the spans at the
conformance harness receiver.

Contract: `instrument_haystack` of `packages/ctxflow-haystack`.

Usage: `python test_haystack.py <case> <mode>`.
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from ctxflow_semconv import (
    AGENT_NAME,
    CTXFLOW_TOOL_NAME,
    LLM_MODEL,
    LLM_OPERATION,
    LLM_TOKENS_INPUT,
    LLM_TOKENS_OUTPUT,
    OPERATION_EXECUTE_TOOL,
    OPERATION_INVOKE_AGENT,
    TOOL_CALL_ID,
)
from harness import OtlpStub
from haystack import Pipeline, component
from haystack.components.agents import Agent
from haystack.dataclasses import ChatMessage, ToolCall
from haystack.tools import Tool
from haystack_integrations.components.connectors.ctxflow import instrument_haystack
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

TIMEOUT_S = 120
WAIT_S = 30
AGENT = "parcel-desk"
MODEL = "walrus-model-1"
INPUT_TOKENS = 11
OUTPUT_TOKENS = 7

SYSTEM = "marker-system-quokka"
QUESTION = "marker-question-zebra"
ANSWER = "marker-answer-walrus"
ARGUMENT = "marker-argument-otter"
RESULT = "marker-result-heron"
TOOL_ERROR = "marker-error-badger"
DESCRIPTION = "marker-description-lynx"
PIPELINE_INPUT = "marker-input-gecko"
MARKERS = [SYSTEM, QUESTION, ANSWER, ARGUMENT, RESULT, TOOL_ERROR, DESCRIPTION, PIPELINE_INPUT]

LOOKUP = "lookup_parcel"
WEIGH = "weigh_parcel"
CALL_IDS = ["call-first-twin", "call-second-twin", "call-that-fails"]


@component
class StubModel:
    """A chat generator at the edge: it asks for the three tool calls, then it answers.

    `pause` is awaited before each async reply.
    """

    def __init__(self, pause: Callable[[], Awaitable[None]] | None = None) -> None:
        self.pause = pause

    def _reply(self, messages: list[ChatMessage]) -> dict[str, list[ChatMessage]]:
        meta = {
            "model": MODEL,
            "usage": {"prompt_tokens": INPUT_TOKENS, "completion_tokens": OUTPUT_TOKENS},
        }
        if any(message.tool_call_results for message in messages):
            return {"replies": [ChatMessage.from_assistant(ANSWER, meta=meta)]}
        calls = [
            ToolCall(tool_name=name, arguments={"parcel": ARGUMENT}, id=call_id)
            for name, call_id in zip((LOOKUP, LOOKUP, WEIGH), CALL_IDS, strict=True)
        ]
        return {"replies": [ChatMessage.from_assistant(tool_calls=calls, meta=meta)]}

    @component.output_types(replies=list[ChatMessage])
    def run(
        self, messages: list[ChatMessage], tools: list[Tool] | None = None
    ) -> dict[str, list[ChatMessage]]:
        return self._reply(messages)

    @component.output_types(replies=list[ChatMessage])
    async def run_async(
        self, messages: list[ChatMessage], tools: list[Tool] | None = None
    ) -> dict[str, list[ChatMessage]]:
        if self.pause is not None:
            await self.pause()
        return self._reply(messages)


@component
class Note:
    """A component of the app that only takes a pipeline input."""

    @component.output_types(text=str)
    def run(self, text: str) -> dict[str, str]:
        return {"text": text}


@component
class Greeter:
    """A component that ends as soon as `ready` returns."""

    def __init__(self, ready: Callable[[], Awaitable[None]]) -> None:
        self.ready = ready

    @component.output_types(text=str)
    def run(self) -> dict[str, str]:
        return {"text": "hello"}

    @component.output_types(text=str)
    async def run_async(self) -> dict[str, str]:
        await self.ready()
        return {"text": "hello"}


def _agent(model: StubModel) -> Agent:
    """An agent with a tool that answers and a tool that fails.

    The two calls of the first tool leave it only together, so they do run in parallel.
    """
    twins = threading.Barrier(2, timeout=WAIT_S)

    def lookup(parcel: str) -> str:
        twins.wait()
        return f"{RESULT} {parcel}"

    def weigh(parcel: str) -> str:
        raise LookupError(f"{TOOL_ERROR} {parcel}")

    parameters = {
        "type": "object",
        "properties": {"parcel": {"type": "string", "description": DESCRIPTION}},
        "required": ["parcel"],
    }
    tools = [
        Tool(name=name, description=DESCRIPTION, parameters=parameters, function=function)
        for name, function in ((LOOKUP, lookup), (WEIGH, weigh))
    ]
    return Agent(chat_generator=model, tools=tools, system_prompt=SYSTEM)


def _messages() -> list[ChatMessage]:
    return [ChatMessage.from_user(QUESTION)]


def _tool_calls(mode: str) -> None:
    """One agent run, with `run` or `run_async`."""
    instrument_haystack()
    agent = _agent(StubModel())
    if mode == "sync":
        result = agent.run(messages=_messages())
    else:
        result = asyncio.run(agent.run_async(messages=_messages()))
    print(json.dumps(result["last_message"].text))


def _content(mode: str) -> None:
    """The agent in a pipeline; `mode` is `<on|off>-<sync|async>`."""
    content, way = mode.split("-")
    instrument_haystack(content=content == "on")
    pipeline = Pipeline()
    pipeline.add_component(AGENT, _agent(StubModel()))
    pipeline.add_component("note", Note())
    data = {AGENT: {"messages": _messages()}, "note": {"text": PIPELINE_INPUT}}
    result = pipeline.run(data) if way == "sync" else asyncio.run(pipeline.run_async(data))
    print(json.dumps(result[AGENT]["last_message"].text))


class Errors(logging.Handler):
    """Every error that the run logs."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _leave_early(mode: str) -> None:
    """Leave `run_async_generator` while the agent waits for its model, then run again.

    `aclose` closes the generator; `abandon` only stops reading it.
    """
    instrument_haystack()
    errors = Errors()
    logging.getLogger().addHandler(errors)
    loop_errors: list[str] = []
    cancelled: list[bool] = []

    async def main() -> dict[str, Any]:
        asyncio.get_running_loop().set_exception_handler(
            lambda loop, context: loop_errors.append(repr(context))
        )
        waiting = asyncio.Event()
        stuck = True

        async def pause() -> None:
            if not stuck:
                return
            waiting.set()
            try:
                await asyncio.sleep(WAIT_S)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        async def ready() -> None:
            async with asyncio.timeout(WAIT_S):
                await waiting.wait()

        pipeline = Pipeline()
        pipeline.add_component(AGENT, _agent(StubModel(pause)))
        pipeline.add_component("greeter", Greeter(ready))
        data: dict[str, Any] = {AGENT: {"messages": _messages()}}

        async def first_output() -> dict[str, Any]:
            outputs = pipeline.run_async_generator(data)
            async for partial in outputs:
                if mode == "aclose":
                    await outputs.aclose()
                return partial
            raise AssertionError("no output")

        first = await first_output()
        async with asyncio.timeout(WAIT_S):
            while not cancelled:
                await asyncio.sleep(0.01)
        # Only up to here: the full run below logs its failing tool, as Haystack does.
        left = errors.messages + loop_errors
        stuck = False
        again = await pipeline.run_async(data)
        return {"first": first, "answer": again[AGENT]["last_message"].text, "errors": left}

    print(json.dumps(asyncio.run(main())))


CASES: dict[str, Callable[[str], None]] = {
    "tool_calls": _tool_calls,
    "content": _content,
    "leave_early": _leave_early,
}


def _execute(case: str, mode: str) -> tuple[list[Span], Any, str]:
    """Run a case in a fresh interpreter: its spans, what it printed and its stderr."""
    clean = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CTXFLOW_", "OTEL_", "OPENINF", "HAYSTACK_"))
    }
    with OtlpStub() as stub:
        env = {
            **clean,
            "PYTHONPATH": os.pathsep.join(sys.path),
            "OTEL_EXPORTER_OTLP_ENDPOINT": stub.endpoint,
            "OTEL_SERVICE_NAME": "haystack-test",
            "HAYSTACK_TELEMETRY_ENABLED": "False",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        done = subprocess.run(
            [sys.executable, __file__, case, mode],
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
        assert done.returncode == 0, done.stderr[-4000:]
        spans = [
            span
            for request in stub.requests
            for resource_spans in request.resource_spans
            for scope_spans in resource_spans.scope_spans
            for span in scope_spans.spans
        ]
    assert spans, f"nothing was exported\n{done.stderr[-4000:]}"
    return spans, json.loads(done.stdout), done.stderr


def _text(value: AnyValue) -> str:
    """An attribute value as text."""
    kind = value.WhichOneof("value")
    assert kind is not None
    return str(getattr(value, kind))


def _attributes(span: Span) -> dict[str, str]:
    return {a.key: _text(a.value) for a in span.attributes}


def _failed(span: Span) -> bool:
    return bool(span.status.code == Status.STATUS_CODE_ERROR)


def _named(spans: list[Span], operation: str) -> list[Span]:
    return [span for span in spans if span.name.startswith(f"{operation} ")]


def _tool_spans(spans: list[Span]) -> dict[str, Span]:
    """The tool spans by call id; each call has one span."""
    tools = _named(spans, OPERATION_EXECUTE_TOOL)
    by_id = {_attributes(span).get(TOOL_CALL_ID, ""): span for span in tools}
    assert len(tools) == len(CALL_IDS), [span.name for span in tools]
    assert sorted(by_id) == sorted(CALL_IDS)
    return by_id


def _assert_tool_calls(spans: list[Span]) -> None:
    """Each call has its name, the id the model gave, and ERROR only if it failed."""
    tools = _tool_spans(spans)
    found = {
        call_id: (span.name, _attributes(span).get(CTXFLOW_TOOL_NAME), _failed(span))
        for call_id, span in tools.items()
    }
    first, second, failing = CALL_IDS
    lookup = (f"{OPERATION_EXECUTE_TOOL} {LOOKUP}", LOOKUP, False)
    assert found == {
        first: lookup,
        second: lookup,
        failing: (f"{OPERATION_EXECUTE_TOOL} {WEIGH}", WEIGH, True),
    }


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_identical_parallel_tool_calls_and_a_failing_one_keep_their_ids(mode: str) -> None:
    """Two identical parallel calls and one that fails, each with its id and status."""
    spans, answer, _ = _execute("tool_calls", mode)
    assert answer == ANSWER
    _assert_tool_calls(spans)


@pytest.mark.parametrize("way", ["sync", "async"])
def test_content_off_sends_no_text_and_keeps_the_structure(way: str) -> None:
    """No text in any attribute, event or status; model, tokens, names and ids stay."""
    spans, answer, _ = _execute("content", f"off-{way}")
    assert answer == ANSWER
    sent = "\n".join(str(span) for span in spans)
    assert [marker for marker in MARKERS if marker in sent] == []

    _assert_tool_calls(spans)
    models = [_attributes(s) for s in spans if LLM_OPERATION in _attributes(s)]
    assert [
        (m.get(LLM_MODEL), m.get(LLM_TOKENS_INPUT), m.get(LLM_TOKENS_OUTPUT)) for m in models
    ] == [(MODEL, str(INPUT_TOKENS), str(OUTPUT_TOKENS))] * 2
    (turn,) = _named(spans, OPERATION_INVOKE_AGENT)
    assert turn.name == f"{OPERATION_INVOKE_AGENT} {AGENT}"
    assert _attributes(turn)[AGENT_NAME] == AGENT

    # The same app sends its text with content on, so the silence above is the switch's.
    with_content = "\n".join(str(span) for span in _execute("content", f"on-{way}")[0])
    for marker in (SYSTEM, QUESTION, ANSWER, ARGUMENT, RESULT):
        assert marker in with_content


@pytest.mark.parametrize("mode", ["aclose", "abandon"])
def test_leaving_run_async_generator_early_does_not_break_the_app(mode: str) -> None:
    """No exception from the integration, no ERROR span, and the app keeps its results."""
    spans, printed, stderr = _execute("leave_early", mode)
    assert printed == {"first": {"greeter": {"text": "hello"}}, "answer": ANSWER, "errors": []}
    assert "Traceback" not in stderr, stderr[-4000:]

    # The run that was left and the full run: both agent spans left the app.
    assert len(_named(spans, OPERATION_INVOKE_AGENT)) == 2
    # The full run's failing tool is the one ERROR; leaving the other run made none.
    assert [span.name for span in spans if _failed(span)] == [f"{OPERATION_EXECUTE_TOOL} {WEIGH}"]


if __name__ == "__main__":
    CASES[sys.argv[1]](sys.argv[2])
