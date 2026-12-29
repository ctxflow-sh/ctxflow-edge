# ctxflow-haystack

[ctxflow](https://ctxflow.sh) for [Haystack](https://haystack.deepset.ai). Call `instrument_haystack()` once and each run of an `Agent` is a turn in ctxflow, with the question, the answer, the model calls, the tool calls with the ids the model gave them, and the documents that retrievers and rankers return. No OpenTelemetry code.

## Install

```sh
pip install ctxflow-haystack
```

Python 3.11+ and `haystack-ai` 3.0 or later (below 4).

To try a development build, pin its version: `pip install ctxflow-haystack==X.Y.ZaN`. Do not use `pip install --pre`: it also takes pre-releases of every dependency, and the result may not import.

## Example

```sh
export OPENAI_API_KEY=<your key>
export OTEL_SERVICE_NAME=support-bot
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"
```

```python
from haystack_integrations.components.connectors.ctxflow import instrument_haystack

instrument_haystack()

from ctxflow_otel import conversation
from haystack import Document
from haystack.components.agents import Agent
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.components.retrievers.in_memory import InMemoryBM25Retriever
from haystack.dataclasses import ChatMessage
from haystack.document_stores.in_memory import InMemoryDocumentStore
from haystack.tools import tool

store = InMemoryDocumentStore()
store.write_documents([Document(content="Our refund window is 30 days.")])
retriever = InMemoryBM25Retriever(store)


@tool
def search_policy(query: str) -> str:
    """Search the refund policy."""
    documents = retriever.run(query=query)["documents"]
    return "\n".join(document.content for document in documents)


agent = Agent(chat_generator=OpenAIChatGenerator(model="gpt-4o-mini"), tools=[search_policy])

with conversation("conv-1", "user-42"):
    result = agent.run(messages=[ChatMessage.from_user("What is the refund window?")])

print(result["last_message"].text)
```

The run is one turn of the conversation `conv-1`: the question and the answer, the calls of `gpt-4o-mini` with their tokens, the call of `search_policy` and, inside it, the retrieval with the document it returned. `run`, `run_async` and streaming work.

## Three ways to start

All three do the same, and it does not matter whether your Haystack components are imported or built before or after.

1. **In your code**: `instrument_haystack()`, as above.
2. **In a pipeline**: add the connector. It needs no connection, and it stays in the pipeline through `dumps()` and `loads()`.

   ```python
   from haystack import Pipeline
   from haystack.components.generators.chat import OpenAIChatGenerator
   from haystack.dataclasses import ChatMessage
   from haystack_integrations.components.connectors.ctxflow import CtxflowConnector

   pipeline = Pipeline()
   pipeline.add_component("ctxflow", CtxflowConnector())
   pipeline.add_component("llm", OpenAIChatGenerator(model="gpt-4o-mini"))

   pipeline.run({"llm": {"messages": [ChatMessage.from_user("Say hello.")]}})
   ```

3. **With no code**: `ctxflow-instrument python app.py`.

`instrument_haystack()` returns `False` and does nothing if `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` names `haystack`.

## Configuration

`instrument_haystack()` and the connector start [`ctxflow-otel`](https://pypi.org/project/ctxflow-otel/), which reads the standard OpenTelemetry variables:

| Variable | Meaning |
|---|---|
| `OTEL_SERVICE_NAME` | The name of your service |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | A ctxflow collector, or the OTLP endpoint of ctxflow |
| `OTEL_EXPORTER_OTLP_HEADERS` | `Authorization=Bearer%20<token>`: the collector token, or the project key |
| `OTEL_SDK_DISABLED` | `true` turns telemetry off; the app runs as usual |

`ctxflow-otel check` tells you if the endpoint and the key work.

A failure of the instrumentation does not reach your app: it is logged once. If another Haystack tracer is active, it is replaced, with a warning.

## What is recorded

| In Haystack | In ctxflow |
|---|---|
| `Agent` run | An agent turn: question (last user message) and answer. The agent name is the name of its component in a `Pipeline`, or of the tool that wraps it, else `Agent` |
| Model call: a chat or text generator, also the one of an agent and `LLM` | Model, messages, tool calls, and the tokens that the generator reports |
| Tool call of an `Agent` | Tool name, call id, arguments, result, and the error if it failed. Do not mark your tools yourself |
| Retriever or web search | A retrieval: the query, when the component takes it as text, and for each document its id, text, text hash and score |
| Ranker | A rerank: the query, when the component takes it as text, and the same data for the documents it returns |
| `Pipeline` run | A span `haystack.pipeline.run` |
| Any other component | A span with its name, only inside a `Pipeline` |

- Model calls, retrievers and rankers are recorded inside a `Pipeline` and also when you call them yourself, for example from a tool function.
- A retriever is a component that returns `documents` and takes none, with a `query` or `query_embedding` input or `Retriever` or `WebSearch` in its class name. A ranker takes and returns `documents`, with a `query` input or `Ranker` in its class name. Your own components count too.
- `FallbackChatGenerator` is one model call. A `SuperComponent` or `PipelineTool` is recorded by the components of its pipeline.
- Of the `meta` of a document, only the ctxflow source keys are sent (`ctxflow.source_id`, `ctxflow.source_version`, `ctxflow.source_hash`, `ctxflow.chunker_version`, `ctxflow.embed_model`).

## Conversations

`with ctxflow_otel.conversation("conv-1", "user-42"):` marks everything inside with the conversation and, optionally, the end user, also the work that Haystack runs in other threads. A model call or retrieval that you make with no agent, pipeline or other span around it is a trace of its own.

## Turn text off

By default the text of prompts, answers, tool arguments and results, queries, documents and errors is sent as it is. To send none of it, use one of:

```python
from haystack_integrations.components.connectors.ctxflow import instrument_haystack

instrument_haystack(content=False)
```

or `CtxflowConnector(content=False)`, or `HAYSTACK_CONTENT_TRACING_ENABLED=false` (also with `ctxflow-instrument`). An explicit `content` wins over the variable, and `content=False` wins over anything set before.

Model, tokens, agent and tool names, call ids, document ids, hashes, scores, source keys, error types, and the conversation and end user ids are still sent. If an id is personal data (an email, for example), give a surrogate id. See [What is sent](https://docs.ctxflow.sh/data-and-privacy/what-is-sent/).

## Limits

- **A streamed pipeline that you leave early.** If you stop reading `run_async_generator` before the end, a span that your app or `conversation(..., turn=...)` opens next joins the trace of that run until the generator is closed, and that conversation can also mark spans of the left run. Close it: `await generator.aclose()`, or `async with contextlib.aclosing(pipeline.run_async_generator(data)) as generator:`.
- **Approved tool calls.** A call that `ConfirmationHook` approves has no call id.
- **A tool as exit condition.** When an agent stops on a tool (`exit_conditions`), its last message has no text, so the turn has no answer.
- **`SentenceWindowRetriever` and `AutoMergingRetriever`** take no query, so the documents they add are not recorded.
- **`conversation(..., turn=...)`** records the message of an exception on its own span, also with text off.

## Coming from OpenInference

If you used `openinference-instrumentation-haystack`:

1. Remove `HaystackInstrumentor().instrument()` of OpenInference, or uninstall the package. If both are active, every span is double. You get a warning only if OpenInference was started before `instrument_haystack()` or the connector. `ctxflow-instrument` does not load OpenInference's when `ctxflow-haystack` is installed.
2. Remove the `ctxflow_otel.tool(...)` marks of your agent tools: each tool call is already recorded.
3. The `OPENINFERENCE_HIDE_*` variables do not apply. Use `content=False`.
4. You no longer need to import your components before instrumenting.

## Documentation

[docs.ctxflow.sh](https://docs.ctxflow.sh). License: Apache-2.0.
