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
from dataclasses import replace
from typing import Any

import pytest
from ctxflow_otel import content_hash, conversation
from ctxflow_semconv import (
    AGENT_NAME,
    CONVERSATION_ID,
    CONVERSATION_TITLE,
    CTXFLOW_TOOL_NAME,
    END_USER_ID,
    LLM_MODEL,
    LLM_OPERATION,
    LLM_TOKENS_INPUT,
    LLM_TOKENS_OUTPUT,
    OPERATION_EXECUTE_TOOL,
    OPERATION_INVOKE_AGENT,
    RETRIEVAL_ITEM_HASHES,
    RETRIEVAL_ITEM_IDS,
    RETRIEVAL_ITEM_SCORES,
    TOOL_CALL_ID,
    TOOL_KIND,
    ToolKind,
)
from harness import OtlpStub
from haystack import Document, Pipeline, component
from haystack.components.agents import Agent
from haystack.components.builders import ChatPromptBuilder
from haystack.components.extractors import LLMMetadataExtractor
from haystack.components.retrievers import MultiRetriever
from haystack.components.retrievers.in_memory import InMemoryBM25Retriever
from haystack.dataclasses import ChatMessage, ToolCall
from haystack.document_stores.in_memory import InMemoryDocumentStore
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
MODEL_ERROR = "marker-crash-ferret"
MARKERS = [SYSTEM, QUESTION, ANSWER, ARGUMENT, RESULT, TOOL_ERROR, DESCRIPTION, PIPELINE_INPUT]

LOOKUP = "lookup_parcel"
WEIGH = "weigh_parcel"
CALL_IDS = ["call-first-twin", "call-second-twin", "call-that-fails"]

DOCUMENT = "marker-document-ibis"
QUERY = f"parcel {QUESTION}"
TOOL_QUERY = f"parcel {ARGUMENT}"
TEXTS = {
    "doc-depot": f"The  parcel {DOCUMENT} waits\nat the depot.",
    "doc-truck": f"A parcel {DOCUMENT} rides the truck to the parcel shop.",
    "doc-shelf": f"Shelf nine holds one parcel {DOCUMENT} and two crates of rope and wire.",
}
RETRIEVER = "archive"
RANKER = "reorder"
SEARCH = "search_archive"
SEARCH_CALL_ID = "call-search"

EXTRACT = "read_labels"
EXTRACT_CALL_ID = "call-extract"
EXTRACT_MODEL = "walrus-extract-1"
EXTRACT_WORKERS = 3
MARK_KEYS = (CONVERSATION_ID, END_USER_ID, CONVERSATION_TITLE)
OUTER_MARKS = ("conv-outer", "user-outer", "Outer talk")
INNER_MARKS = ("conv-inner", "user-inner", "Inner talk")
MULTI = "both-archives"
SHARDS = (("doc-depot", "doc-truck"), ("doc-shelf",))


@component
class StubModel:
    """A chat generator at the edge: it asks for its tool calls, then it answers.

    `pause` is awaited before each async reply; `error` is raised instead of a reply.
    """

    def __init__(
        self,
        pause: Callable[[], Awaitable[None]] | None = None,
        error: Exception | None = None,
        calls: list[ToolCall] | None = None,
    ) -> None:
        self.pause = pause
        self.error = error
        self.calls = (
            [
                ToolCall(tool_name=name, arguments={"parcel": ARGUMENT}, id=call_id)
                for name, call_id in zip((LOOKUP, LOOKUP, WEIGH), CALL_IDS, strict=True)
            ]
            if calls is None
            else calls
        )

    def _reply(self, messages: list[ChatMessage]) -> dict[str, list[ChatMessage]]:
        if self.error is not None:
            raise self.error
        meta = {
            "model": MODEL,
            "usage": {"prompt_tokens": INPUT_TOKENS, "completion_tokens": OUTPUT_TOKENS},
        }
        if not self.calls or any(message.tool_call_results for message in messages):
            return {"replies": [ChatMessage.from_assistant(ANSWER, meta=meta)]}
        return {"replies": [ChatMessage.from_assistant(tool_calls=self.calls, meta=meta)]}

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


@component
class Reverser:
    """A ranker: the documents in the opposite order, with its own scores."""

    @component.output_types(documents=list[Document])
    def run(self, query: str, documents: list[Document]) -> dict[str, list[Document]]:
        return {
            "documents": [
                replace(document, score=float(len(documents) - position))
                for position, document in enumerate(reversed(documents))
            ]
        }


@component
class ExtractModel:
    """The chat generator of an extractor: its calls leave only together, one per thread."""

    def __init__(self) -> None:
        self.together = threading.Barrier(EXTRACT_WORKERS, timeout=WAIT_S)

    @component.output_types(replies=list[ChatMessage])
    def run(self, messages: list[ChatMessage]) -> dict[str, list[ChatMessage]]:
        self.together.wait()
        meta = {
            "model": EXTRACT_MODEL,
            "usage": {"prompt_tokens": INPUT_TOKENS, "completion_tokens": OUTPUT_TOKENS},
        }
        return {"replies": [ChatMessage.from_assistant('{"topic": "parcel"}', meta=meta)]}


class TrimmingRetriever(InMemoryBM25Retriever):
    """A retriever of the app: what its parent finds, without the last document.

    No `@component`: it rebuilds the class, and `super()` without arguments would fail in it.
    """

    @component.output_types(documents=list[Document])
    def run(
        self,
        query: str,
        filters: dict[str, Any] | None = None,
        top_k: int | None = None,
        scale_score: bool | None = None,
    ) -> dict[str, list[Document]]:
        found = super().run(query, filters, top_k, scale_score)
        return {"documents": found["documents"][:-1]}

    @component.output_types(documents=list[Document])
    async def run_async(
        self,
        query: str,
        filters: dict[str, Any] | None = None,
        top_k: int | None = None,
        scale_score: bool | None = None,
    ) -> dict[str, list[Document]]:
        found = await super().run_async(query, filters, top_k, scale_score)
        return {"documents": found["documents"][:-1]}


def _items(documents: list[Document]) -> list[tuple[str, float | None]]:
    return [(document.id, document.score) for document in documents]


def _store() -> InMemoryDocumentStore:
    store = InMemoryDocumentStore()
    store.write_documents(
        [Document(id=key, content=text, meta={"note": DOCUMENT}) for key, text in TEXTS.items()]
    )
    return store


def _rag(store: InMemoryDocumentStore, way: str) -> dict[str, Any]:
    """Retriever, ranker, prompt builder and model: the items of the first two, and the answer."""
    pipeline = Pipeline()
    pipeline.add_component(RETRIEVER, InMemoryBM25Retriever(document_store=store))
    pipeline.add_component(RANKER, Reverser())
    template = [
        ChatMessage.from_user("{% for d in documents %}{{ d.content }}{% endfor %} {{ query }}")
    ]
    pipeline.add_component("prompt", ChatPromptBuilder(template=template, required_variables="*"))
    pipeline.add_component("model", StubModel(calls=[]))
    pipeline.connect(f"{RETRIEVER}.documents", f"{RANKER}.documents")
    pipeline.connect(f"{RANKER}.documents", "prompt.documents")
    pipeline.connect("prompt.prompt", "model.messages")
    data: dict[str, Any] = {
        RETRIEVER: {"query": QUERY},
        RANKER: {"query": QUERY},
        "prompt": {"query": QUERY},
    }
    wanted = {RETRIEVER, RANKER}
    result = (
        pipeline.run(data, include_outputs_from=wanted)
        if way == "sync"
        else asyncio.run(pipeline.run_async(data, include_outputs_from=wanted))
    )
    return {
        RETRIEVER: _items(result[RETRIEVER]["documents"]),
        RANKER: _items(result[RANKER]["documents"]),
        "answer": result["model"]["replies"][0].text,
    }


def _search_in_a_tool(store: InMemoryDocumentStore, way: str) -> list[tuple[str, float | None]]:
    """An agent whose tool calls a retriever directly: the items the retriever gave."""
    retriever = InMemoryBM25Retriever(document_store=store)
    found: list[Document] = []

    def search(query: str) -> str:
        found.extend(retriever.run(query=query)["documents"])
        return " ".join(str(document.content) for document in found)

    async def search_async(query: str) -> str:
        found.extend((await retriever.run_async(query=query))["documents"])
        return " ".join(str(document.content) for document in found)

    tool = Tool(
        name=SEARCH,
        description=DESCRIPTION,
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        function=search,
        async_function=search_async,
    )
    call = ToolCall(tool_name=SEARCH, arguments={"query": TOOL_QUERY}, id=SEARCH_CALL_ID)
    agent = Agent(chat_generator=StubModel(calls=[call]), tools=[tool])
    if way == "sync":
        agent.run(messages=_messages())
    else:
        asyncio.run(agent.run_async(messages=_messages()))
    return _items(found)


def _rag_case(way: str) -> None:
    """One RAG pipeline run."""
    instrument_haystack()
    print(json.dumps(_rag(_store(), way)))


def _content_items(mode: str) -> None:
    """A RAG pipeline and a retriever called in a tool; `mode` is `<on|off>-<sync|async>`."""
    content, way = mode.split("-")
    instrument_haystack(content=content == "on")
    store = _store()
    printed = _rag(store, way)
    printed[SEARCH] = _search_in_a_tool(store, way)
    print(json.dumps(printed))


def _conversation_in_a_tool(mode: str) -> None:
    """An agent whose tool opens a conversation and calls an extractor directly.

    `mode` is `<nested|alone>-<sync|async>`: `nested` runs the agent in another conversation.
    """
    around, way = mode.split("-")
    instrument_haystack()
    extractor = LLMMetadataExtractor(
        prompt="Label {{ document.content }}",
        chat_generator=ExtractModel(),
        max_workers=EXTRACT_WORKERS,
    )
    labelled: list[int] = []

    def read_labels() -> str:
        conversation_id, end_user_id, title = INNER_MARKS
        with conversation(conversation_id, end_user_id=end_user_id, title=title):
            documents = [Document(content=text) for text in TEXTS.values()]
            labelled.append(len(extractor.run(documents=documents)["documents"]))
        return "labelled"

    tool = Tool(
        name=EXTRACT,
        description=DESCRIPTION,
        parameters={"type": "object", "properties": {}},
        function=read_labels,
    )
    call = ToolCall(tool_name=EXTRACT, arguments={}, id=EXTRACT_CALL_ID)
    agent = Agent(chat_generator=StubModel(calls=[call]), tools=[tool])

    def run() -> None:
        if way == "sync":
            agent.run(messages=_messages())
        else:
            asyncio.run(agent.run_async(messages=_messages()))

    if around == "nested":
        conversation_id, end_user_id, title = OUTER_MARKS
        with conversation(conversation_id, end_user_id=end_user_id, title=title):
            run()
    else:
        run()
    print(json.dumps(labelled))


def _rag_agent(mode: str) -> None:
    """An agent with `documents` in its state and a `query` prompt variable.

    `mode` is `<direct|pipeline>-<sync|async>`.
    """
    place, way = mode.split("-")
    instrument_haystack()
    agent = Agent(
        chat_generator=StubModel(calls=[]),
        user_prompt='{% message role="user" %}{{ query }}{% endmessage %}',
        state_schema={"documents": {"type": list[Document]}},
    )
    inputs: dict[str, Any] = {
        "messages": [],
        "query": QUERY,
        "documents": [Document(id=key, content=text) for key, text in TEXTS.items()],
    }
    if place == "direct":
        result = agent.run(**inputs) if way == "sync" else asyncio.run(agent.run_async(**inputs))
    else:
        pipeline = Pipeline()
        pipeline.add_component(AGENT, agent)
        data = {AGENT: inputs}
        result = (pipeline.run(data) if way == "sync" else asyncio.run(pipeline.run_async(data)))[
            AGENT
        ]
    print(json.dumps(result["last_message"].text))


def _shard(keys: tuple[str, ...]) -> InMemoryDocumentStore:
    store = InMemoryDocumentStore()
    store.write_documents([Document(id=key, content=TEXTS[key]) for key in keys])
    return store


def _multi_retriever(mode: str) -> None:
    """A `MultiRetriever` of two retrievers in a conversation.

    `mode` is `<direct|pipeline>-<sync|async>`.
    """
    place, way = mode.split("-")
    instrument_haystack()
    multi = MultiRetriever(
        retrievers={
            f"shard-{number}": InMemoryBM25Retriever(document_store=_shard(keys))
            for number, keys in enumerate(SHARDS)
        }
    )
    conversation_id, end_user_id, title = INNER_MARKS
    with conversation(conversation_id, end_user_id=end_user_id, title=title):
        if place == "direct":
            result = (
                multi.run(query=QUERY)
                if way == "sync"
                else asyncio.run(multi.run_async(query=QUERY))
            )
        else:
            pipeline = Pipeline()
            pipeline.add_component(MULTI, multi)
            data = {MULTI: {"query": QUERY}}
            result = (
                pipeline.run(data) if way == "sync" else asyncio.run(pipeline.run_async(data))
            )[MULTI]
    print(json.dumps(_items(result["documents"])))


def _subclass_retriever(mode: str) -> None:
    """A retriever that calls `super()`; `mode` is `<direct|pipeline>-<sync|async>`."""
    place, way = mode.split("-")
    instrument_haystack()
    retriever = TrimmingRetriever(document_store=_store())
    if place == "direct":
        result = (
            retriever.run(query=QUERY)
            if way == "sync"
            else asyncio.run(retriever.run_async(query=QUERY))
        )
    else:
        pipeline = Pipeline()
        pipeline.add_component(RETRIEVER, retriever)
        data = {RETRIEVER: {"query": QUERY}}
        result = (pipeline.run(data) if way == "sync" else asyncio.run(pipeline.run_async(data)))[
            RETRIEVER
        ]
    print(json.dumps(_items(result["documents"])))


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


def _chain(error: BaseException, raised: BaseException) -> list[tuple[str, bool]]:
    """The type of an error and of its causes, and which of them is the object `raised`."""
    chain: list[tuple[str, bool]] = []
    current: BaseException | None = error
    while current is not None:
        chain.append((type(current).__name__, current is raised))
        current = current.__cause__
    return chain


def _model_error(way: str) -> None:
    """The model fails, with content off, in an agent called directly and in a pipeline."""
    instrument_haystack(content=False)
    raised = LookupError(f"{MODEL_ERROR} {QUESTION}")
    agent = _agent(StubModel(error=raised))
    pipeline = Pipeline()
    pipeline.add_component(AGENT, _agent(StubModel(error=raised)))
    data: dict[str, Any] = {AGENT: {"messages": _messages()}}
    calls: list[Callable[[], object]] = (
        [lambda: agent.run(messages=_messages()), lambda: pipeline.run(data)]
        if way == "sync"
        else [
            lambda: asyncio.run(agent.run_async(messages=_messages())),
            lambda: asyncio.run(pipeline.run_async(data)),
        ]
    )
    caught: list[list[tuple[str, bool]]] = []
    for call in calls:
        try:
            call()
        except Exception as error:
            caught.append(_chain(error, raised))
    print(json.dumps({"caught": caught, "message": str(raised)}))


class Errors(logging.Handler):
    """Every error that the run logs, but Haystack's own for the tool that fails."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if not message.startswith(f"Failed to invoke Tool `{WEIGH}`"):
            self.messages.append(message)


def _leave_early(mode: str) -> None:
    """Leave `run_async_generator` while the agent waits for its model, then run again.

    `mode` is `<aclose|abandon>-<waited|at_once>`: `aclose` closes the generator and `abandon`
    only stops reading it; the second run starts after the first is cancelled, or right away.
    """
    exit_way, start = mode.split("-")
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
                if exit_way == "aclose":
                    await outputs.aclose()
                return partial
            raise AssertionError("no output")

        async def first_cancelled() -> None:
            async with asyncio.timeout(WAIT_S):
                while not cancelled:
                    await asyncio.sleep(0.01)

        first = await first_output()
        if start == "waited":
            await first_cancelled()
        stuck = False
        again = await pipeline.run_async(data)
        await first_cancelled()
        return {"first": first, "answer": again[AGENT]["last_message"].text}

    printed = asyncio.run(main())
    print(json.dumps({**printed, "errors": errors.messages + loop_errors}))


CASES: dict[str, Callable[[str], None]] = {
    "tool_calls": _tool_calls,
    "content": _content,
    "content_items": _content_items,
    "rag": _rag_case,
    "model_error": _model_error,
    "leave_early": _leave_early,
    "conversation_in_a_tool": _conversation_in_a_tool,
    "rag_agent": _rag_agent,
    "multi_retriever": _multi_retriever,
    "subclass_retriever": _subclass_retriever,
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


def _values(span: Span, key: str) -> list[Any]:
    """The values of a list attribute."""
    (value,) = [a.value for a in span.attributes if a.key == key]
    return [getattr(item, str(item.WhichOneof("value"))) for item in value.array_value.values]


def _of_kind(spans: list[Span], kind: ToolKind) -> list[Span]:
    return [span for span in spans if _attributes(span).get(TOOL_KIND) == kind]


def _assert_items(span: Span, name: str, items: list[list[Any]]) -> None:
    """The span has the name of its component and the items it returned, in order."""
    assert _attributes(span)[CTXFLOW_TOOL_NAME] == name
    ids = [key for key, _ in items]
    assert ids, "the component returned nothing"
    assert _values(span, RETRIEVAL_ITEM_IDS) == ids
    assert _values(span, RETRIEVAL_ITEM_HASHES) == [content_hash(TEXTS[key]) for key in ids]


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
    """No text in any attribute, event or status; model, tokens, names and ids stay.

    Also with a model that fails: the error reaches the caller unchanged.
    """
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

    spans, printed, _ = _execute("model_error", way)
    original = ["LookupError", True]
    assert printed["caught"] == [[original], [["PipelineRuntimeError", False], original]]
    assert MODEL_ERROR in printed["message"]
    sent = "\n".join(str(span) for span in spans)
    assert [marker for marker in [*MARKERS, MODEL_ERROR] if marker in sent] == []
    # Every span of the two runs holds the failing model call, or is it.
    assert [s.name for s in spans if not (_failed(s) and _attributes(s).get("error.type"))] == []
    crashed = [_attributes(s) for s in spans if LLM_OPERATION in _attributes(s)]
    assert [model["error.type"].rsplit(".")[-1] for model in crashed] == ["LookupError"] * 2
    assert len(_named(spans, OPERATION_INVOKE_AGENT)) == 2

    # For items: a pipeline, and a retriever called directly in a tool function.
    spans, printed, _ = _execute("content_items", f"off-{way}")
    sent = "\n".join(str(span) for span in spans)
    assert [marker for marker in [*MARKERS, DOCUMENT] if marker in sent] == []
    retrievals = {
        _attributes(span)[CTXFLOW_TOOL_NAME]: span for span in _of_kind(spans, ToolKind.RETRIEVAL)
    }
    assert len(_of_kind(spans, ToolKind.RETRIEVAL)) == 2
    assert sorted(retrievals) == sorted([RETRIEVER, InMemoryBM25Retriever.__name__])
    (rerank,) = _of_kind(spans, ToolKind.RERANK)
    for span, name, items in (
        (retrievals[RETRIEVER], RETRIEVER, printed[RETRIEVER]),
        (rerank, RANKER, printed[RANKER]),
        (
            retrievals[InMemoryBM25Retriever.__name__],
            InMemoryBM25Retriever.__name__,
            printed[SEARCH],
        ),
    ):
        _assert_items(span, name, items)
        assert _values(span, RETRIEVAL_ITEM_SCORES) == [score for _, score in items]

    with_content = "\n".join(str(s) for s in _execute("content_items", f"on-{way}")[0])
    for marker in (DOCUMENT, QUESTION, ARGUMENT):
        assert marker in with_content


@pytest.mark.parametrize("way", ["sync", "async"])
def test_rag_pipeline_with_a_ranker_gives_its_items(way: str) -> None:
    """One retrieval and one rerank span with their items; the model call; one trace."""
    spans, printed, _ = _execute("rag", way)
    assert printed["answer"] == ANSWER
    # The ranker changed the order, so each span has to hold its own.
    assert [key for key, _ in printed[RANKER]] == [key for key, _ in printed[RETRIEVER]][::-1]
    (retrieval,) = _of_kind(spans, ToolKind.RETRIEVAL)
    _assert_items(retrieval, RETRIEVER, printed[RETRIEVER])
    (rerank,) = _of_kind(spans, ToolKind.RERANK)
    _assert_items(rerank, RANKER, printed[RANKER])
    names = [_attributes(span).get(CTXFLOW_TOOL_NAME) for span in spans]
    assert (names.count(RETRIEVER), names.count(RANKER)) == (1, 1)
    (model,) = [_attributes(s) for s in spans if LLM_OPERATION in _attributes(s)]
    assert (model[LLM_MODEL], model[LLM_TOKENS_INPUT], model[LLM_TOKENS_OUTPUT]) == (
        MODEL,
        str(INPUT_TOKENS),
        str(OUTPUT_TOKENS),
    )
    assert len({span.trace_id for span in spans}) == 1


@pytest.mark.parametrize("start", ["waited", "at_once"])
@pytest.mark.parametrize("exit_way", ["aclose", "abandon"])
def test_leaving_run_async_generator_early_does_not_break_the_app(
    exit_way: str, start: str
) -> None:
    """No exception from the integration, no ERROR span, and the app keeps its results.

    A later run in the same task is a trace of its own.
    """
    spans, printed, stderr = _execute("leave_early", f"{exit_way}-{start}")
    assert printed == {"first": {"greeter": {"text": "hello"}}, "answer": ANSWER, "errors": []}
    assert "Traceback" not in stderr, stderr[-4000:]

    # The run that was left and the full run: both agent spans left the app.
    turns = _named(spans, OPERATION_INVOKE_AGENT)
    assert len(turns) == 2
    # Two runs, two traces, each with its own root and its own agent turn.
    traces = {span.trace_id for span in turns}
    assert len(traces) == 2
    assert {span.trace_id for span in spans} == traces
    roots = [span.trace_id for span in spans if not span.parent_span_id]
    assert sorted(roots) == sorted(traces)
    # The full run's failing tool is the one ERROR; leaving the other run made none.
    assert [span.name for span in spans if _failed(span)] == [f"{OPERATION_EXECUTE_TOOL} {WEIGH}"]


def _marks(span: Span) -> tuple[str | None, ...]:
    attributes = _attributes(span)
    return tuple(attributes.get(key) for key in MARK_KEYS)


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("around", ["nested", "alone"])
def test_conversation_opened_in_a_tool_marks_the_model_calls_of_worker_threads(
    around: str, way: str
) -> None:
    """Every model call of the extractor has the marks of the innermost conversation."""
    spans, labelled, _ = _execute("conversation_in_a_tool", f"{around}-{way}")
    assert labelled == [len(TEXTS)]
    models = [span for span in spans if LLM_OPERATION in _attributes(span)]
    inner = [span for span in models if _attributes(span)[LLM_MODEL] == EXTRACT_MODEL]
    assert [_marks(span) for span in inner] == [INNER_MARKS] * len(TEXTS)
    # Under the span of the tool, the worker threads stay in the trace of the run.
    assert len({span.trace_id for span in spans}) == 1

    # Outside the block: the agent turn and its own two model calls.
    (turn,) = _named(spans, OPERATION_INVOKE_AGENT)
    outside = [turn, *(span for span in models if span not in inner)]
    assert len(outside) == 3
    around_marks = OUTER_MARKS if around == "nested" else (None, None, None)
    assert [_marks(span) for span in outside] == [around_marks] * 3


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("place", ["direct", "pipeline"])
def test_rag_agent_with_documents_and_query_is_one_agent_turn(place: str, way: str) -> None:
    """Sockets like those of a ranker do not make an agent a ranker or a retriever."""
    spans, answer, _ = _execute("rag_agent", f"{place}-{way}")
    assert answer == ANSWER
    (turn,) = _named(spans, OPERATION_INVOKE_AGENT)
    attributes = _attributes(turn)
    assert attributes[AGENT_NAME] == (AGENT if place == "pipeline" else "Agent")
    assert (attributes["input.value"], attributes["output.value"]) == (QUERY, ANSWER)
    (model,) = [_attributes(s) for s in spans if LLM_OPERATION in _attributes(s)]
    assert (model[LLM_MODEL], model[LLM_TOKENS_INPUT], model[LLM_TOKENS_OUTPUT]) == (
        MODEL,
        str(INPUT_TOKENS),
        str(OUTPUT_TOKENS),
    )
    assert _of_kind(spans, ToolKind.RERANK) + _of_kind(spans, ToolKind.RETRIEVAL) == []
    assert [s.name for s in spans if RETRIEVAL_ITEM_IDS in _attributes(s)] == []


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("place", ["direct", "pipeline"])
def test_multi_retriever_in_a_conversation_gives_marked_spans_in_one_trace(
    place: str, way: str
) -> None:
    """One span for the `MultiRetriever` and one for each retriever in it."""
    spans, items, _ = _execute("multi_retriever", f"{place}-{way}")
    found = {key for key, _ in items}
    assert found == {key for keys in SHARDS for key in keys}
    retrievals = _of_kind(spans, ToolKind.RETRIEVAL)
    name = MULTI if place == "pipeline" else MultiRetriever.__name__
    inner = InMemoryBM25Retriever.__name__
    assert sorted(
        (_attributes(s)[CTXFLOW_TOOL_NAME], sorted(_values(s, RETRIEVAL_ITEM_IDS)))
        for s in retrievals
    ) == sorted([(name, sorted(found)), *((inner, sorted(keys)) for keys in SHARDS)])
    assert [s.name for s in spans if _marks(s) != INNER_MARKS] == []
    assert len({span.trace_id for span in spans}) == 1


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("place", ["direct", "pipeline"])
def test_retriever_subclass_that_calls_super_gives_one_span(place: str, way: str) -> None:
    """One call is one retrieval span, with the items that the call returned."""
    spans, items, _ = _execute("subclass_retriever", f"{place}-{way}")
    assert len(items) == len(TEXTS) - 1
    (retrieval,) = _of_kind(spans, ToolKind.RETRIEVAL)
    name = RETRIEVER if place == "pipeline" else TrimmingRetriever.__name__
    _assert_items(retrieval, name, items)


if __name__ == "__main__":
    CASES[sys.argv[1]](sys.argv[2])
