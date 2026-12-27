"""A LangChain or LangGraph run over messages is one agent turn.

Each case runs a real agent or graph, with a fake chat model, in a fresh interpreter (this file
run as a script) and reads the spans at the conformance harness receiver. `ctxflow` starts the SDK
with `ctxflow_otel.init()` and `instrument_langchain()`; `plain` is the same OpenInference
instrumentor on the OpenTelemetry SDK alone, the reference for what must not change.

Contract: the "LangChain and LangGraph" section of the README of `packages/otel`.

Usage: `python test_langchain.py <case> <ctxflow|plain>`.
"""

import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, TypedDict

import httpx
import pytest
from harness import OtlpStub
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    BaseMessage,
    HumanMessage,
)
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status

TIMEOUT_S = 120
QUESTION = "Where is the parcel zebra-7?"
ANSWER = "It left the walrus depot today."
EARLIER_ANSWER = "Hello, how can I help you?"
AGENT = "parcel-desk"
PARTIAL_TEXT = "The parcel is near the otter"
THOUGHT = "Look for the zebra crate first."
PROVIDER_ERROR = "quota of the heron account is exhausted"
DECISIONS = {"decisions": [{"type": "approve"}]}


class Welcome(AgentMiddleware[AgentState[Any], None]):
    """A middleware with work before the agent, so the first node is not the model."""

    def before_agent(self, state: AgentState[Any], runtime: Runtime[None]) -> None:
        """Change nothing."""


class BrokenModel(FakeListChatModel):
    """A chat model whose call fails."""

    def _call(self, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("model is down")


def _middleware() -> None:
    agent = create_agent(FakeListChatModel(responses=[ANSWER]), middleware=[Welcome()], name=AGENT)
    agent.invoke({"messages": [HumanMessage(QUESTION)]})


def _model_error() -> None:
    agent = create_agent(BrokenModel(responses=[ANSWER]), name=AGENT)
    with pytest.raises(RuntimeError, match="model is down"):
        agent.invoke({"messages": [HumanMessage("Hi"), HumanMessage(QUESTION)]})


class HttpModel(BaseChatModel):
    """A chat model that asks a provider over HTTP and fails as its client does.

    The error carries the HTTP response, which LangChain writes into the result of the failed call.
    Streamed by the caller, the chunks of `before_failure` arrive first.
    """

    url: str
    before_failure: list[str | list[str | dict[Any, Any]]]

    @property
    def _llm_type(self) -> str:
        return "http-model"

    def _fail(self) -> None:
        httpx.post(self.url, trust_env=False, timeout=10).raise_for_status()
        raise AssertionError("the provider stub answers with an error")

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self._fail()
        return ChatResult(generations=[])

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        for content in self.before_failure:
            yield ChatGenerationChunk(message=AIMessageChunk(content=content))
        self._fail()


class RateLimited(BaseHTTPRequestHandler):
    """A provider that refuses every request."""

    def do_POST(self) -> None:
        body = json.dumps({"error": {"message": PROVIDER_ERROR}}).encode()
        self.send_response(429)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def date_time_string(self, timestamp: float | None = None) -> str:
        """One date, so the answers of two runs are the same."""
        return "Thu, 01 Jan 2026 00:00:00 GMT"

    def log_message(self, format: str, *args: object) -> None:
        """Keep the output quiet."""


def _provider_error(
    stream: bool = False, before_failure: list[str | list[str | dict[Any, Any]]] | None = None
) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), RateLimited)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        model = HttpModel(
            url=f"http://127.0.0.1:{server.server_port}/chat",
            before_failure=before_failure or [],
        )
        agent = create_agent(model, name=AGENT)
        with pytest.raises(httpx.HTTPStatusError):
            if stream:
                # Only a stream of the model keeps what arrived before the failure.
                list(model.stream([HumanMessage(QUESTION)]))
            else:
                agent.invoke({"messages": [HumanMessage(QUESTION)]})
    finally:
        server.shutdown()
        server.server_close()


def _resume(value: object = "yes") -> None:
    def approve(state: MessagesState) -> dict[str, list[AIMessage]]:
        interrupt("Look it up?")
        return {"messages": [AIMessage(ANSWER)]}

    graph = StateGraph(MessagesState)
    graph.add_node("approve", approve)
    graph.add_edge(START, "approve")
    graph.add_edge("approve", END)
    agent = graph.compile(name=AGENT, checkpointer=InMemorySaver())
    history: list[AnyMessage] = [
        HumanMessage("Hi"),
        AIMessage(EARLIER_ANSWER),
        HumanMessage(QUESTION),
    ]
    agent.invoke({"messages": history}, {"configurable": {"thread_id": "t"}})
    agent.invoke(Command(resume=value), {"configurable": {"thread_id": "t"}})


class Documents(TypedDict):
    """The state of an ingestion graph: no messages."""

    documents: list[str]


def _no_messages() -> None:
    def split(state: Documents) -> Documents:
        return {"documents": [word for text in state["documents"] for word in text.split()]}

    graph = StateGraph(Documents)
    graph.add_node("split", split)
    graph.add_edge(START, "split")
    graph.add_edge("split", END)
    graph.compile(name="ingest").invoke({"documents": ["two words"]})


def _answered() -> None:
    agent = create_agent(FakeListChatModel(responses=[ANSWER]), name=AGENT)
    agent.invoke({"messages": [HumanMessage(QUESTION)]})


CASES: dict[str, Callable[[], None]] = {
    "middleware": _middleware,
    "model_error": _model_error,
    "resume": _resume,
    "resume_object": partial(_resume, DECISIONS),
    "http_error": _provider_error,
    "http_error_stream": partial(_provider_error, stream=True),
    "partial_text": partial(_provider_error, stream=True, before_failure=[PARTIAL_TEXT]),
    "partial_block": partial(
        _provider_error,
        stream=True,
        before_failure=[[{"type": "reasoning", "reasoning": THOUGHT, "index": 0}]],
    ),
    "no_messages": _no_messages,
    "answered": _answered,
}


def _app(case: str, mode: str) -> None:
    """Start the instrumentation, run the case, flush."""
    if mode == "ctxflow":
        import ctxflow_otel
        from ctxflow_otel.langchain import instrument_langchain

        provider = ctxflow_otel.init()
        assert instrument_langchain()
    else:
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider()
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        LangChainInstrumentor().instrument(tracer_provider=provider)
    CASES[case]()
    provider.shutdown()


@dataclass(frozen=True)
class Exported:
    """One span as the receiver got it."""

    name: str
    trace: str
    root: bool
    error: bool
    error_message: str
    events: list[str]
    attributes: dict[str, str]


def _text(value: AnyValue) -> str:
    """An attribute value as text."""
    kind = value.WhichOneof("value")
    assert kind is not None
    return str(getattr(value, kind))


def _execute(
    script: str, case: str, mode: str = "ctxflow", extra: dict[str, str] | None = None
) -> tuple[list[Exported], str]:
    """Run a case of `script` in a fresh interpreter: the spans it exported and its stdout."""
    clean = {
        k: v for k, v in os.environ.items() if not k.startswith(("CTXFLOW_", "OTEL_", "OPENINF"))
    }
    with OtlpStub() as stub:
        env = {
            **clean,
            "PYTHONPATH": os.pathsep.join(sys.path),
            "OTEL_EXPORTER_OTLP_ENDPOINT": stub.endpoint,
            "OTEL_SERVICE_NAME": "langchain-test",
            "NO_PROXY": "127.0.0.1,localhost",
            **(extra or {}),
        }
        done = subprocess.run(
            [sys.executable, script, case, mode],
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        spans = [
            Exported(
                name=span.name,
                trace=span.trace_id.hex(),
                root=not span.parent_span_id,
                error=span.status.code == Status.STATUS_CODE_ERROR,
                error_message=span.status.message,
                events=[event.name for event in span.events],
                attributes={a.key: _text(a.value) for a in span.attributes},
            )
            for request in stub.requests
            for resource_spans in request.resource_spans
            for scope_spans in resource_spans.scope_spans
            for span in scope_spans.spans
        ]
    return spans, done.stdout


def _run(case: str, mode: str = "ctxflow", extra: dict[str, str] | None = None) -> list[Exported]:
    """The spans of a case of this file, in the order they ended."""
    spans, _ = _execute(__file__, case, mode, extra)
    assert spans, "nothing was exported"
    return spans


def _roots(spans: list[Exported]) -> list[Exported]:
    return [span for span in spans if span.root]


def _marks(span: Exported) -> dict[str, str]:
    """The `ctxflow.agent.*` attributes of a span."""
    return {k: v for k, v in span.attributes.items() if k.startswith("ctxflow.agent.")}


def _llm(spans: list[Exported]) -> Exported:
    """The span of the one model call."""
    (llm,) = [s for s in spans if s.attributes.get("openinference.span.kind") == "LLM"]
    return llm


def _assert_turn(span: Exported) -> None:
    assert _marks(span) == {"ctxflow.agent.operation": "invoke", "ctxflow.agent.name": AGENT}


def _side(span: Exported, side: str) -> dict[str, str]:
    """Every attribute that holds the text of one side of a span."""
    prefixes = (f"{side}.", f"llm.{side}_messages.")
    return {k: v for k, v in span.attributes.items() if k.startswith(prefixes)}


def _assert_plain_text(span: Exported, side: str, text: str) -> None:
    """The side is this plain text and nothing else: one text per side on the root run."""
    assert _side(span, side) == {f"{side}.value": text, f"{side}.mime_type": "text/plain"}


def test_agent_with_middleware_is_one_turn_on_the_root_run() -> None:
    """The root run has name, question and answer; no inner node is changed."""
    spans = _run("middleware")
    (root,) = _roots(spans)
    _assert_turn(root)
    _assert_plain_text(root, "input", QUESTION)
    _assert_plain_text(root, "output", ANSWER)
    assert any("before_agent" in span.name for span in spans)
    assert [span.name for span in spans if _marks(span)] == [root.name]


def test_model_error_keeps_the_question_and_invents_no_answer() -> None:
    """ERROR status, agent and the last human message as the question; no answer.

    The span of the failed model call has no output either, and keeps its status and input.
    """
    spans = _run("model_error")
    (root,) = _roots(spans)
    assert root.error
    _assert_turn(root)
    _assert_plain_text(root, "input", QUESTION)
    assert _side(root, "output") == {}
    llm = _llm(spans)
    reference = _llm(_run("model_error", "plain"))
    # OpenInference writes an empty result as the output of a failed call: it must not leave.
    assert json.loads(reference.attributes["output.value"])["generations"] == [[]]
    assert _side(llm, "output") == {}
    assert llm.error
    assert llm.error_message == reference.error_message
    assert "model is down" in llm.error_message
    assert llm.events == reference.events
    assert QUESTION in llm.attributes["input.value"]
    assert llm.attributes["input.mime_type"] == reference.attributes["input.mime_type"]
    messages = {k: v for k, v in llm.attributes.items() if k.startswith("llm.input_messages.")}
    assert QUESTION in messages.values()
    assert messages == {
        k: v for k, v in reference.attributes.items() if k.startswith("llm.input_messages.")
    }


def _without_run_ids(attributes: dict[str, str]) -> dict[str, str]:
    """Attributes of two runs compare equal: the ids LangChain makes for each run are removed."""
    run_id = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}")
    return {key: run_id.sub("<run>", value) for key, value in attributes.items()}


def _assert_same_failure(llm: Exported, reference: Exported) -> None:
    """The status, the error and the input of the failed call are those of OpenInference."""
    assert llm.error
    # The message names the stub, whose port changes with each run.
    port = re.compile(r"127\.0\.0\.1:\d+")
    assert port.sub("<stub>", llm.error_message) == port.sub("<stub>", reference.error_message)
    assert "429" in llm.error_message
    assert llm.events == reference.events == ["exception"]
    assert QUESTION in llm.attributes["input.value"]
    assert any(
        value == QUESTION
        for key, value in llm.attributes.items()
        if key.startswith("llm.input_messages.")
    )


@pytest.mark.parametrize("case", ["http_error", "http_error_stream"], ids=["invoke", "stream"])
def test_failed_call_with_a_provider_error_has_no_output(case: str) -> None:
    """A failed model call: a result that only holds the provider error does not leave."""
    llm = _llm(_run(case))
    reference = _llm(_run(case, "plain"))
    # What OpenInference writes: one empty generation that carries the body of the HTTP error.
    assert PROVIDER_ERROR in reference.attributes["output.value"]
    assert _side(llm, "output") == {}
    _assert_same_failure(llm, reference)


@pytest.mark.parametrize(
    ("case", "partial_output"),
    [("partial_text", PARTIAL_TEXT), ("partial_block", THOUGHT)],
    ids=["text", "content-block"],
)
def test_failed_call_with_a_partial_output_keeps_it(case: str, partial_output: str) -> None:
    """A failed model call: a generation that is not empty leaves as it was."""
    llm = _llm(_run(case))
    reference = _llm(_run(case, "plain"))
    assert partial_output in reference.attributes["output.value"]
    assert partial_output in llm.attributes.get("output.value", "")
    assert _without_run_ids(_side(llm, "output")) == _without_run_ids(_side(reference, "output"))
    _assert_same_failure(llm, reference)


@pytest.mark.parametrize(
    ("case", "question"), [("resume", "yes"), ("resume_object", None)], ids=["text", "object"]
)
def test_resume_of_an_interrupted_graph_has_the_answer(case: str, question: str | None) -> None:
    """The interrupted run has no answer, not even an earlier one; the resumed run has its own.

    A text `resume` is the question of the resumed run; an object keeps the serialized command.
    """
    interrupted, resumed = _roots(_run(case))
    stopped, reference = _roots(_run(case, "plain"))
    _assert_turn(interrupted)
    _assert_plain_text(interrupted, "input", QUESTION)
    # No answer after the last human message: no output at all, neither the earlier answer nor the
    # serialized state that OpenInference wrote.
    assert EARLIER_ANSWER in stopped.attributes["output.value"]
    assert _side(interrupted, "output") == {}
    _assert_turn(resumed)
    _assert_plain_text(resumed, "output", ANSWER)
    assert "resume" in reference.attributes["input.value"]
    if question is None:
        assert _side(resumed, "input") == _side(reference, "input")
    else:
        _assert_plain_text(resumed, "input", question)


def test_graph_without_messages_is_left_as_it_was() -> None:
    """A graph run, no agent, no `messages`: not a turn, the same attributes as without ctxflow."""
    (root,) = _roots(_run("no_messages"))
    (reference,) = _roots(_run("no_messages", "plain"))
    assert json.loads(reference.attributes["metadata"])["ls_integration"] == "langgraph"
    assert root.attributes == reference.attributes
    assert _marks(root) == {}


@pytest.mark.parametrize(
    ("variable", "hidden", "side", "shown_side", "shown"),
    [
        ("OPENINFERENCE_HIDE_INPUTS", QUESTION, "input", "output", ANSWER),
        ("OPENINFERENCE_HIDE_OUTPUTS", ANSWER, "output", "input", QUESTION),
    ],
    ids=["inputs", "outputs"],
)
def test_hidden_text_stays_hidden(
    variable: str, hidden: str, side: str, shown_side: str, shown: str
) -> None:
    """The hidden text is in no attribute of the turn; the other side is still its plain text."""
    spans = _run("answered", extra={variable: "true"})
    (root,) = _roots(spans)
    _assert_turn(root)
    assert root.attributes.get(f"{side}.value") == "__REDACTED__"
    assert not [key for key, value in root.attributes.items() if hidden in value]
    _assert_plain_text(root, shown_side, shown)


if __name__ == "__main__":
    _app(sys.argv[1], sys.argv[2])
