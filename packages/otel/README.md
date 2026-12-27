# ctxflow-otel

ctxflow OpenTelemetry distribution for Python: conversation and pipeline identity from baggage and the read-side item identity on top of the OpenTelemetry SDK. The text leaves: prompts, answers, chunk text, tool results and exceptions reach ctxflow as the app wrote them, with chunk ids as stored and plain sha256 hashes (see [What is sent](https://docs.ctxflow.sh/data-and-privacy/what-is-sent/); if your data must not leave your network, run ctxflow self-hosted). The extras activate the instrumentations they need (`[mcp]`, `[llamaindex]`, `[langchain]`); any other one (OpenInference, Traceloop...) you install yourself (see Haystack below). Pydantic AI and Google ADK emit their own spans and need no extra (see their sections below). The tested frameworks and versions are listed in the [repository README](https://github.com/ctxflow-sh/ctxflow-edge#supported-frameworks).

Streamed OpenAI-compatible chat completions report token usage only when the request asks for it (`stream_options={"include_usage": True}`); see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls) for what each framework does.

## Quickstart

Requires Python 3.11 or later.

```sh
pip install ctxflow-otel         # or ctxflow-otel[mcp] to propagate identity through MCP (mcp 1.x and 2.x)
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # a ctxflow collector, or the ctxflow OTLP endpoint
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"   # the collector token (or the project key for the core)
```

Check a host's setup (config, exporter endpoint and API key; with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`, the core as the collector reaches it):

```sh
ctxflow-otel check          # or: python -m ctxflow_otel check; exit code 1 if a check failed
```

When the core accepts the key, `check` also asks it which project and environment the key belongs to and when data last arrived there (`GET /v1/whoami`, which ingests nothing), so you can see that the key is the one you meant (Development or Production) and that your data reaches it:

```text
ok: identity: key targets project "Support Bot", environment "Development", last event 3 min ago
```

`no events yet` means nothing was ingested for that environment. When the key is for a Development or Staging environment (the core says it in `environment.kind`), `check` adds a warning, because that data shows only in that environment, not in Production:

```text
warn: identity: key targets environment "Development" (development), not production: data sent with this key shows only there. For production data, create a key in the project's Production environment.
```

A custom environment, a Production key and a core that does not send `kind` (older) give no warning. A core without that endpoint gives a `warn:` line and the other checks are unchanged; the line never makes `check` fail.

Three integration levels:

```sh
# 0 lines of code
ctxflow-instrument python app.py
```

```python
# 1 line: configures the SDK in process
import ctxflow_otel

ctxflow_otel.init()  # idempotent; returns the TracerProvider
```

```python
# Processors only: you own the TracerProvider
ctxflow_otel.attach(provider)
```

Identity: `with ctxflow_otel.conversation("conv-42", end_user_id="u1"): ...` marks the active span (if any) and every span started inside with the conversation, and opens no span of its own. The first mark wins: a span that already belongs to another conversation keeps its id. A block that marks no span (no active span and nothing started inside) logs one warning per process. By default the marks are in the process-local context only: this process's spans carry them and they reach the backend with the spans. `propagate=True` also puts the id and the end user in the baggage, so they travel to the services you call (for example an MCP server). The baggage travels in plain HTTP headers to every service the process calls, third parties too; the backend resolves the marks per trace from the spans, so downstream spans do not need them. A block with the id of the enclosing conversation (this process's mark, else the incoming baggage) reopens it: it keeps the outer title and end user unless it passes its own. A block with another id inherits nothing, so no user is attributed to another conversation. The conversation keys of the baggage around the block never leak inside. An exception in the block is recorded on the active span, if any (no span is opened), with `ctxflow.conversation.id` on the `exception` event. A turn (`agent_turn`) opens a span: without an active span it starts a trace, so two turns are two traces with the same conversation id; inside an active span (for example an HTTP request) it is that span's child.

Agent turn: `with ctxflow_otel.agent_turn("support-bot") as turn: ...` runs a block as one turn, an `invoke_agent support-bot` span (use it when no instrumented framework makes one). The short form is `with ctxflow_otel.conversation("conv-42", turn="support-bot") as turn: ...`: it opens the same span inside the conversation. `turn.set_input(question)` and `turn.set_output(answer)` set `input.value` and `output.value` as plain text; they raise `RuntimeError` outside the block and `ValueError` for a non-string.

Data processing: a pipeline groups the steps of one run of a job; a step is one named unit of work with artifacts in and out. Artifacts are the link between a pipeline and the conversations that later read its output.

```python
from ctxflow_otel import artifact, chunk_id, pipeline, step

with pipeline("sync-2026-12-03", name="crm-sync"):
    doc = artifact("document", "crm/42", hash="v7")
    with step("split", inputs=[doc]) as s:
        for i, text in enumerate(split(doc)):
            s.output(
                artifact("chunk", chunk_id("crm/42", "v7", "splitter-1", i)), derived_from=[doc]
            )
```

`pipeline(id)` marks the active span (if any) and every span started inside with `ctxflow.pipeline.id` (and the name and the parent) and opens no span. The first mark wins, and a block that marks no span logs one warning per process. `step(name, inputs=(), *, attempt=None, propagate=False)` opens the step span of the pipeline around it: `step <name>`, with the inputs when it starts and the outputs when it ends. `pipeline(id, step=name)` opens the same span; the same id as the block around it reopens that pipeline. Outside a pipeline, `step()` opens the span with no pipeline keys and logs one warning. It does not inherit `propagate` from the pipeline: pass it to put the keys in the baggage. Without an active span a step starts a trace, so the steps of a pipeline are separate traces that share the pipeline id. An error marks the step span and propagates, and the outputs declared before it are kept. `inputs=` and `attempt=` need `step=` in `pipeline()`. Like `conversation`, its keys are process-local by default; `propagate=True` also puts them in the baggage (same warning), and the block does not inherit an outer pipeline. Without `step=`, an exception is recorded on the active span, if any: it has the run mark, the ERROR status and the `exception` event, so a job that fails before its first step shows as a failed run with no steps. `ingest_span` and `data_write_span` inside a `pipeline` block add its id, name and parent. `chunk_id` gives the deterministic chunk id, and `delete_span` marks a deletion in an ingestion: with chunk ids only those chunks leave the index, without chunk ids the whole document does. See [section 4.8 of the SDK specification](https://github.com/ctxflow-sh/ctxflow-edge/blob/main/docs/sdk-spec.md).

Optional title: `conversation("conv-42", title="Alta de empleado")` also sets `ctxflow.conversation.title` on every span inside (trimmed; empty after trimming raises `ValueError`). The title is not baggage, with or without `propagate`: it stays in the process and is not sent to other services. A nested block with the same conversation id inherits it (and the end user); one with another id starts without either; an inner `title` always wins.

`CTXFLOW_CUSTODY` and `CTXFLOW_HMAC_KEY` of pre-release builds are ignored, with one warning at startup. Hashes in the ingestion sections below are plain sha256.

Span attributes: the provider that `init()` or `ctxflow-instrument` builds has no limit on the number of attributes of a span (the OpenTelemetry default is 128). Set `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` or `OTEL_ATTRIBUTE_COUNT_LIMIT` to limit it. A `TracerProvider` you build yourself (`attach()`, or `init()` over it) keeps its own limits.

## Prompts

`prompt()` runs a block with the live version of a prompt that you manage in ctxflow. Your ctxflow server has to support prompt download.

```python
import ctxflow_otel
from opentelemetry import trace

ctxflow_otel.init()
tracer = trace.get_tracer("my-app")
LOCAL_TEXT = "You answer questions about {{product}}."

with ctxflow_otel.conversation("conv-42"):
    with ctxflow_otel.prompt("support-answer", fallback=LOCAL_TEXT) as p:
        with tracer.start_as_current_span("chat", attributes={"gen_ai.operation.name": "chat"}):
            system = p.render(product="Acme")  # call your model here
```

`p.text` is the text, `p.render(...)` fills its `{{name}}` variables (values are `str`), and `p.version` is `None` with the fallback. The spans that start inside the block carry `ctxflow.prompt.name` and `ctxflow.prompt.version`. ctxflow shows the prompt of a turn from its model-call spans: an instrumentor makes them; a span that you make by hand needs `gen_ai.operation.name` (`chat`, `text_completion` or `generate_content`), as above. A prompt can have several live versions, each with a share of the conversations. One conversation keeps one version; without a conversation, pass the same `key=` to keep it.

The download uses `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` when both are set (set them if you export through a collector), else your OTLP traces endpoint and its `Authorization` header. The copy is fresh for 60 seconds, then refreshed in the background. Only the first use waits, 2 seconds at most; in async code use `async with` so that the event loop is not blocked. With no copy and a failed download, the block takes `fallback`, or raises `RuntimeError` without one. Full rules: [SDK specification, section 4.11](https://github.com/ctxflow-sh/ctxflow-edge/blob/main/docs/sdk-spec.md#411-prompts-prompt).

Use one `prompt()` per block: one object shared by blocks that overlap is not supported.

For a streamed response, open the block inside the generator: a generator that is first read after the block has ended has no mark. With the names of the example above:

```python
def answer():
    with ctxflow_otel.prompt("support-answer", fallback=LOCAL_TEXT) as p:
        yield p.render(product="Acme")  # yield what your model streams


print("".join(answer()))  # or return StreamingResponse(answer())
```

## Tool calls

When no instrumentation makes a span for the tool calls of your agent (Haystack is one case), mark them yourself with `tool(name, call_id=None)`. It opens the span `execute_tool <name>` with `ctxflow.tool.kind` `tool`, `ctxflow.tool.name` and, if you pass it, `ctxflow.tool.call_id` (the id the model gave to the call). The status stays unset when the tool returns (ctxflow shows a finished span with no error as ok); an exception is recorded (`exception` event, `error.type`, ERROR status) and propagates. It works as a decorator of a plain sync or async function (a generator or an object with an async `__call__` raises `TypeError`; one span per call; the name, signature and docstring of the function stay) and as a context manager (`with` or `async with`, used once):

```python
import ctxflow_otel


@ctxflow_otel.tool("lookup_policy")
def lookup_policy(query: str) -> str: ...


with ctxflow_otel.tool("lookup_policy", call_id=call.id):  # when you run the call yourself
    result = run_lookup(call.arguments)
```

## Selection steps

LlamaIndex node postprocessors need no code (see [LlamaIndex node postprocessors](#llamaindex-node-postprocessors)). For any other step of your application that receives retrieved items and passes on only some of them (a reranker, a decision model, a filter, a cut to a token budget), mark it with `selection`. It opens the span `retrieval.select` and records what the step received and what it kept, so you declare nothing twice:

```python
import ctxflow_otel

chunks = [
    {"id": "a", "text": "Refunds take 5 days."},
    {"id": "b", "text": "Orders ship on Monday."},
]


@ctxflow_otel.selection("decision_model")
def decide(chunks, word):  # received: the first argument; kept: what it returns
    return [chunk for chunk in chunks if word in chunk["text"]]


decide(chunks, "Refunds")

with ctxflow_otel.selection("fit_prompt", items=chunks, reason="token budget") as step:
    chunks = chunks[:5]
    step.keep(chunks)
```

`selection(name, reason=None, *, items=None, source=None, key=None)` is a context manager (`with` or `async with`, used once) and a decorator of a plain sync or async function (a generator raises `TypeError`, as in `tool()`).

- As a decorator, the step received the first argument (`self` and `cls` do not count) and kept what the function returns. `items="name"` names another parameter. The function gets and returns the same objects.
- As a context manager, pass what the step received in `items` and call `keep()` with what it kept, as objects or ids. Calls add up. `keep([])` says that it kept nothing. A string or number on its own that the step received (by value or by id) takes the hash, score and metadata of that item. When everything received was an object, any other string is read as a text: it is the received item with the same text, or else only its hash is sent; any other number is an id. In the other cases it is an item and goes through `key`; without `key`, if what you gave as received is not a list of items, a string is sent only as its hash.
- An item is a LlamaIndex node, a LangChain document, a mapping or any object with `node_id`, `id_` or `id`, or a plain string or integer id. A `{node, score}` wrapper (`NodeWithScore`) is one item. `key=lambda item: ...` gives the id instead; a plain string is then the text of the item, so its hash is sent. An entry that cannot be read, or on which `key` raises, keeps its place with an empty id and hash.
- A plain string with a line break or more than 256 characters is a text, not an id: only its hash is sent, and one warning points to `key`.
- Only ids, the `score` of each item (when all of them have one), the sha256 of its text and the source keys of its metadata (`ctxflow.source_id`, `ctxflow.source_version`, `ctxflow.source_hash`, `ctxflow.chunker_version`, `ctxflow.embed_model`) are written on this span. The text and the other metadata are not.
- `source="crm"` says that the items are records of that data source (`ctxflow.data.source`). The ids leave as you give them: if a key is personal data, pass a surrogate id.
- Without `keep()`, or when the function does not return a list or a tuple of items, the span does not say what was kept and one warning is logged. An exception marks the span as an error and propagates unchanged.
- A pair `(item, score)` in a list, as LangChain's `similarity_search_with_score` returns, is one item with that score. An object with its score on its own, such as `(document, 0.5)`, is not a list of items: a document with its score must be inside a list.
- A value with any other list or tuple inside, such as `(chunks, scores)`, is not a list of items (a named tuple row is an object, not a list): a function that returns one needs the `with` form, `with ctxflow_otel.selection("rerank", items=chunks) as step:` and `step.keep(kept)`.

## LlamaIndex node postprocessors

With `llama-index-core` 0.14.x installed, `init()` or `ctxflow-instrument` makes one `retrieval.select` span for every call of `postprocess_nodes` or `apostprocess_nodes`, with no code: a `SimilarityPostprocessor`, your own `BaseNodePostprocessor` or a reranker, alone or inside a query engine. It is named after the class and has the attributes of `selection`: ids, scores, text hashes and source keys, never the text. A call gets no step of its own only when another span is known to hold it: an OpenInference reranker span with exactly the received nodes as input documents and the returned ones as output documents, a `selection` of yours inside the call that received the same items and kept what the call returns, or a `selection` of yours around the call that received the same items (same texts or same ids, in the same order). In doubt the step is written, so you may see it twice (for example with `hide_inputs`, or with a span of yours between the `selection` and the call). Inside a `selection` over the same nodes, the first filter is not reported apart. A postprocessor called inside another one gets a child step of the outer one, while the outer call runs and in the same trace (inside a reranker that OpenInference reports, its step hangs from the reranker span). The spans are added when the outermost call returns and are never the current span. Not covered: a class that overrides `postprocess_nodes` or `apostprocess_nodes` itself without calling the base method. Opt out with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=ctxflow_llamaindex_select` (or `*`). `llama_index` does not turn these steps off, so you keep them when you instrument OpenInference yourself.

`attach()` does not enable it. Call it yourself:

```python
from ctxflow_otel.postprocessors import instrument_postprocessors

instrument_postprocessors()
```

## Record reads

A tool that returns records (rows of a table, resources of an API) declares which ones, by id and version and never by content:

```python
from ctxflow_otel import declare_data_read


def get_customer(customer_id: str) -> dict:
    row = db.fetch_customer(customer_id)
    declare_data_read(
        "sql", "client.customers", [row["id"]], [row["updated_at"].isoformat()]
    )  # inside the tool span
    return row
```

`data_read(kind, source, ids, versions=None, *, status=None, row_count=None, truncated=None, title=None)` is the pure function that returns the `ctxflow.data.*` attributes (use it to write them on a span you own); `declare_data_read` writes them on the current span, which must be the tool's own span and not a child client span such as a database call. Called with no active span, or when the current span is not recording (it ended or was sampled out), it writes nothing and logs one warning on the `ctxflow_otel.data_read` logger (once per process): call it inside the tool's execution, before the span ends. `kind` is `"sql"` or `"api"`; `source` is a table or an endpoint template (`GET /customers/{id}`); `versions` has the same order as `ids`. An aggregate has no primary key: pass `[]`. Invalid values are left out, never raised (rules in the SDK specification, section 4.5).

Ids leave as you declare them, as chunk ids do. If a key is personal data (an email, a national id), pass a surrogate id instead.

## Record writes

An app or an ETL that writes records declares which ones, by id and new version and never by content. One `data.write` span carries the whole list:

```python
from ctxflow_otel import data_write_span

rows = db.upsert_customers(batch)
ids = [r["id"] for r in rows]
versions = [r["updated_at"].isoformat() for r in rows]
with data_write_span("client.customers", ids, versions):
    pass  # the span marks the write; start it after the write, with the new versions
```

`data_write(source, ids, versions=None)` is the pure function that returns the `ctxflow.data.*` attributes; `data_write_span(source, ids, versions=None)` starts the `data.write` span with them. `versions` has the same order as `ids`. Invalid values are left out, never raised (same rules as the reads, SDK specification, section 4.6).

Ids leave as you declare them. If a key is personal data (an email, a national id), pass a surrogate id instead. Only source, ids and versions leave, never the content of a record.

## Declared operation

A tool or a call can state what it does to the client system with one of `read`, `write`, `update` or `delete`. On a tool, inside the tool:

```python
from ctxflow_otel import declare_data_operation

declare_data_operation("update")  # the span of the tool
```

A call that the instrumentation cannot classify (for example a `POST /graphql` that only reads) needs the attribute on its own span. With the OpenTelemetry HTTP instrumentations, set it in their `request_hook`, which receives the span of the request:

```python
from ctxflow_otel import data_operation
from opentelemetry.instrumentation.requests import RequestsInstrumentor


def request_hook(span, request):
    if request.method == "POST" and request.url.endswith("/graphql"):
        span.set_attributes(data_operation("read"))


RequestsInstrumentor().instrument(request_hook=request_hook)
```

`request_hook` exists in `opentelemetry-instrumentation-requests` and `opentelemetry-instrumentation-httpx` (the request object differs: check the instrumentation).

`data_operation(operation)` is the pure function that returns `{"ctxflow.data.operation": operation}`; `declare_data_operation(operation)` writes it on the current span. A value that is not one of the four gives no attributes, never an error (SDK specification, section 4.7). The declaration belongs to the span that carries it: a tool states what the tool does and its child spans do not inherit it, and the receiver shows it next to what the calls of the tool do. To state the operation of one specific call, put it on that call's own span.

## LlamaIndex agent, LLM and tool spans

`pip install "ctxflow-otel[llamaindex]"` also installs `openinference-instrumentation-llama-index`. `ctxflow-instrument` activates it when `llama-index-core` is installed, so a `FunctionAgent` (or any LlamaIndex app) exports its agent/workflow, LLM, tool and retriever spans with no manual code. ctxflow activates it itself, with `skip_dep_check`: the stock OpenInference entry point is skipped by OpenTelemetry in a normal app (it declares `llama-index-multi-modal-llms-openai` as a dependency), and ctxflow does not load it.

- Text leaves as the app wrote it, retrieved documents and their metadata included. Embeddings are always hidden (`hide_embeddings_text`, `hide_embeddings_vectors`: the embedding span would repeat the query and carry the full vector). To hide more, set the `OPENINFERENCE_HIDE_*` variables (for example `OPENINFERENCE_HIDE_INPUTS=true`). The embedding spans' `input.value` (the text being embedded) is only hidden by `OPENINFERENCE_HIDE_INPUTS`, which hides prompts too.
- The retriever spans are kept: they feed the read-side item identity. With them, a manual `retrieval` span around a LlamaIndex retriever is not needed. If you keep one inside an agent tool, the two spans are siblings and both carry the same items; outside an agent (a plain retriever call under your own span) the retriever span is a child of yours.
- **Name the agent and the turn.** OpenInference does not emit the name of a `FunctionAgent`. Open the turn with `with ctxflow_otel.conversation("conv-42", turn="support-bot"): ...`: it makes the `invoke_agent support-bot` span that names the agent.
- Streaming: `OpenAI(..., additional_kwargs={"stream_options": {"include_usage": True}})` makes a streamed call report tokens (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)).
- Opt out with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=llama_index`. The steps of the [node postprocessors](#llamaindex-node-postprocessors) stay on.
- `init()` and `attach(provider)` do not activate it, so a `LlamaIndexInstrumentor().instrument(config=TraceConfig(...))` of your own (after `init()`) is the one in effect. Under `ctxflow-instrument` such a call has no effect (the instrumentor already runs; OpenTelemetry only logs that it is already instrumented): use the `OPENINFERENCE_HIDE_*` variables, or set `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=llama_index` and make your own call.

## LangChain and LangGraph

For an agent made with `create_agent`, [`langchain-ctxflow`](https://pypi.org/project/langchain-ctxflow/) adds this and the end user with one middleware, with no launcher.

```sh
pip install "ctxflow-otel[langchain]"
ctxflow-instrument python app.py
```

This needs no code. If you use `init()` or `attach(provider)`, turn on the instrumentation yourself (with `attach`, make your provider the global one first):

```python
import ctxflow_otel
from ctxflow_otel.langchain import instrument_langchain

ctxflow_otel.init()
instrument_langchain()
```

LangChain agents (`create_agent`), LangGraph graphs and chains export their node, LLM, tool and retriever spans. Tested with `langchain` 1.6.0, `langgraph` 1.3.3 and `openinference-instrumentation-langchain` 0.1.93 (see `e2e/scenarios`).

**One run is one turn.** The outer span of a run is an agent turn when the run is one of these:

- A LangChain agent (`create_agent`) or a Deep Agent.
- A LangGraph graph whose input or output has `messages` (a list or one message).

A chain, a prompt, a model or a tool that you call on its own is not a turn. A graph with no `messages` (for example an ingestion graph) is not a turn either. Their spans do not change, and neither do inner nodes and sub-agents that run inside a tool. The one exception is a model call that fails: if its output is empty (no text, no tool calls and no content, only the error of the provider at most), its span leaves without that output. The error stays on the span.

This was tested with LangGraph 1.1.6 and later. An older LangGraph may not mark a run as a graph run. Then its spans arrive as before.

What the turn has:

- The agent name is the name of the agent or graph: `create_agent(name="billing")` or `StateGraph.compile(name="support")`. Without a name it is `LangGraph`.
- The question is the text of the last human message of the input. If that message has no text (for example only an image), the turn has no question text, and ctxflow may show the raw input of the model call.
- The answer is the text of the last AI message with text that comes after the last human message of the output. A run that fails, stops at an interrupt before it answers or ends with only tool calls has no answer. An agent with `response_format` can answer with no AI text: if the run produced a structured response, the answer is then that `structured_response` as JSON.
- When you resume an interrupted graph, the turn has the answer. If you resume with a text (`Command(resume="yes")`), that text is the question. With any other value, the input stays as LangGraph wrote it.
- On this span, these two texts replace the message lists that OpenInference writes. The inner spans keep their messages.

Other notes:

- Text leaves as the app wrote it. To hide it, set the `OPENINFERENCE_HIDE_*` variables (for example `OPENINFERENCE_HIDE_INPUTS=true`). Hidden text stays hidden in the turn. If you hide both inputs and outputs, an agent is still a turn, with `__REDACTED__` as its texts, and a `StateGraph` is not a turn.
- If you limit the length of attributes (`OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT`), ctxflow cannot read a message list that the limit cuts, so that side of the turn stays as cut. If the limit cuts the `metadata` attribute, the run is not a turn.
- The retriever spans get the read-side item identity, so you do not need a manual `retrieval` span around a LangChain retriever.
- Streaming: `ChatOpenAI` asks for token usage on a streamed call by default only against the default OpenAI endpoint. With another endpoint, pass `stream_usage=True` (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)).
- A run whose name contains "agent" (in any case) has the OpenInference span kind AGENT, also when it is a node or a tool.
- Opt out with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=langchain`.

## Pydantic AI

No extra: Pydantic AI (`pydantic-ai-slim` 2.x) emits its own OpenTelemetry spans, and `ctxflow-otel` only has to be the SDK that receives them. Turn them on in your code, once, before you run an agent:

```python
from pydantic_ai import Agent

Agent.instrument_all()  # or Agent(..., instrument=True) for one agent
```

Under `ctxflow-instrument` or after `init()`, Pydantic AI uses the global tracer provider, so nothing else is needed. With `attach(provider)` pass your provider: `Agent.instrument_all(InstrumentationSettings(tracer_provider=provider))` (`from pydantic_ai.agent import InstrumentationSettings`). Without `instrument_all()` or `instrument=True` the agent exports no spans.

- Spans (instrumentation version 5, the default): `invoke_agent <name>` for the run, `chat <model>` for each model request and `execute_tool <tool>` for each tool call, all with `gen_ai.operation.name`. Name the agent (`Agent(..., name="support-bot")`): `gen_ai.agent.name` comes from it.
- Attributes: `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.provider.name`, `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` on `chat`; `gen_ai.input.messages`, `gen_ai.output.messages` and `gen_ai.system_instructions` (JSON, `parts` format); `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` and `gen_ai.tool.call.id` on `execute_tool`. The run span carries the sum of the run in `gen_ai.aggregated_usage.input_tokens` and `gen_ai.aggregated_usage.output_tokens` (a custom namespace, so it is never added to the per-request counts).
- Conversation: `ctxflow_otel.conversation(...)` sets the conversation and wins. Without it ctxflow takes Pydantic AI's `gen_ai.conversation.id`, which is a new id for every run unless you pass `message_history` or `agent.run(..., conversation_id=...)`, so each run is its own conversation.
- Text leaves as the app wrote it. To keep prompts, answers and tool text out, pass `InstrumentationSettings(include_content=False)`.
- Streaming: the OpenAI chat model asks for token usage on streamed requests itself (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)).
- Known gaps: Pydantic AI leaves the span status unset on success (it sets only errors); ctxflow shows a finished span with no error as `ok`. It has no retrieval span: a retriever you call in a tool needs your own `retrieval` span (see Record reads).

## Google ADK

No extra: Google ADK (`google-adk` 2.x) emits its own OpenTelemetry spans through the global tracer provider, so `ctxflow-instrument` or `init()` is enough. With `attach(provider)` make that provider the global one (`opentelemetry.trace.set_tracer_provider(provider)`): ADK has no per-agent provider.

```sh
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY   # prompts, answers, tool arguments and results on the spans
ctxflow-instrument python app.py
```

- Spans (the default schema, GenAI conventions): `invoke_workflow <root agent>` for the run (the root), `invoke_agent <agent>` under it, `generate_content <model>` for each model request and `execute_tool <tool>` for each tool call. The agent name is `gen_ai.agent.name` on `invoke_agent`, `generate_content` and `execute_tool` (the root carries `gen_ai.workflow.name`); `gen_ai.conversation.id` is ADK's session id.
- Model and tokens: `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.provider.name`, `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` on `generate_content`. A model that goes through ADK's LiteLLM model keeps its LiteLLM name (`openai/gpt-4o-mini`) in `gen_ai.request.model`.
- Conversation: `ctxflow_otel.conversation(...)` sets the conversation and wins. Without it ctxflow takes ADK's `gen_ai.conversation.id`, the session id, which is stable for the session.
- Text: ADK records no content unless `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` is `SPAN_ONLY` (or `SPAN_AND_EVENT`). Then `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result` are on the spans. The value `true` maps to `EVENT_ONLY`, which puts the content on log events and not on the spans. A single run can override the variable: `from google.adk.agents.run_config import RunConfig`, `from google.adk.telemetry import TelemetryConfig`, `from google.adk.telemetry.context import ContentCapturingMode`, then `RunConfig(telemetry=TelemetryConfig(capture_message_content=ContentCapturingMode.SPAN_ONLY))`; `ADK_TELEMETRY_IGNORE_RUN_CONFIG=1` disables that per-run override. `ADK_TELEMETRY_SCHEMA_VERSION_OPT_IN=1` selects the older ADK format instead (different span names and attributes); this page describes the default.
- Streaming: ADK's LiteLLM model asks for token usage on streamed requests itself (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)).
- Known gaps: ADK leaves the span status unset on success; ctxflow shows a finished span with no error as `ok`. It has no retrieval span: a retriever you call in a tool needs your own `retrieval` span (see Record reads). ADK maps the provider's tool-call finish reason to `STOP`, so the `finish_reasons` of a model request that asks for a tool is `stop`.

## OpenLLMetry and Langfuse

Both write to the OpenTelemetry provider that `ctxflow-instrument` (or `init()`) registers, so install them as you would without ctxflow and start the app with `ctxflow-instrument python app.py`. The conversation and the end user of `conversation(...)` are on every span they create. Each has a runnable example that the end-to-end tests exercise: [OpenLLMetry](https://github.com/ctxflow-sh/ctxflow-edge/blob/main/e2e/scenarios/openllmetry-py/openllmetry_app.py) and [Langfuse](https://github.com/ctxflow-sh/ctxflow-edge/blob/main/e2e/scenarios/langfuse/langfuse_app.py).

- **Text leaves as the app wrote it.** Both capture prompts, answers and tool inputs and outputs by default; the `OPENINFERENCE_HIDE_*` variables do not apply to either. For OpenLLMetry set `TRACELOOP_TRACE_CONTENT=false`. For Langfuse, pass `mask=` to `Langfuse(...)`: it masks the input, output and metadata the SDK writes (the OpenAI drop-in included) when it writes them, so ctxflow receives the masked values too. `LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED=false`, or `@observe(capture_input=False, capture_output=False)` on one function, stops the decorator from capturing arguments and return values. `mask_otel_spans` is different: it acts only on what the Langfuse client sends to Langfuse, not on the spans ctxflow receives.
- **Streaming tokens.** Neither adds `stream_options` to your request: a streamed OpenAI call has token counts only if you pass `stream_options={"include_usage": True}` (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)). Both read the usage from the last chunk.
- **Many instrumentors start.** `traceloop-sdk` installs about 40 instrumentation packages, and `ctxflow-instrument` activates each one whose library is installed, including non-AI ones (HTTP clients, databases, `threading`) that add spans, and some that overlap with OpenInference instrumentors you also use. Pick what runs with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` (a comma-separated list of entry point names, for example `requests,urllib3,threading`).
- **OpenLLMetry** (`traceloop-sdk` and `opentelemetry-instrumentation-openai` 0.64): `ctxflow-instrument` finds the OpenAI instrumentation as any other instrumentor. The `@agent`, `@tool`, `@workflow` and `@task` decorators do nothing until `Traceloop.init(...)` has run, and `init` needs an exporter or a processor (without one it asks for a Traceloop API key). `init` adds its processor to the provider that is already registered, so ctxflow stays the destination: give it an exporter that discards the spans (a `SpanExporter` whose `export` returns `SpanExportResult.SUCCESS`), or one that sends to a second backend if you want both. Spans carry `traceloop.*` and `gen_ai.*` attributes, with the agent name in `gen_ai.agent.name`.
- **Langfuse** (Python SDK 5.x, built on OpenTelemetry): `@observe` and `from langfuse.openai import OpenAI` need no ctxflow code. When a provider is already registered the Langfuse client adds its processor to it, so the spans leave for ctxflow and also for Langfuse. To send only to ctxflow, create the client once with a discarding exporter (the same kind as above): `Langfuse(public_key="unused", secret_key="unused", span_exporter=DiscardExporter())`. No Langfuse server is needed and nothing waits at exit. Without `span_exporter`, the client needs real keys and a reachable `LANGFUSE_BASE_URL`, or its export retries in the background and logs errors. Spans carry `langfuse.observation.*` attributes (type, model name, usage details).

## Haystack agent, LLM and retriever spans

Tested with `haystack-ai` 3.6 and `openinference-instrumentation-haystack` 0.1.59 (`pip install ctxflow-otel haystack-ai openinference-instrumentation-haystack`; ctxflow has no `haystack` extra). Haystack itself exports no OpenTelemetry spans: its own tracing hooks (`haystack.tracing.enable_tracing`) take a tracer you provide, and this release has no OpenTelemetry one. The OpenInference instrumentor wraps `Pipeline.run`, every component `run` and the component step of a pipeline, so an app gets, with no manual span for them: `Agent.run` and the pipelines as chain spans, one LLM span per `OpenAIChatGenerator` call (model, messages, tool calls, token counts) and one retriever span per retriever (the documents, so the read-side item identity works).

```python
import ctxflow_otel
from haystack.components.agents import Agent
from haystack.components.generators.chat import OpenAIChatGenerator
from openinference.instrumentation.haystack import HaystackInstrumentor
# ... every Haystack component module your app uses is imported above this line

ctxflow_otel.init()
HaystackInstrumentor().instrument()
```

- **Import the components first, and launch with `python app.py`.** The instrumentor wraps the `run` of the component classes that are already imported when `instrument()` runs. `Pipeline.run` is always wrapped, and a component that runs inside a `Pipeline` is wrapped when it runs, but a component you call directly (`Agent.run`, a generator or a retriever outside a `Pipeline`) is wrapped only if it was imported first. `ctxflow-instrument` instruments before your code imports anything, and then your own `instrument()` does nothing (it is already instrumented), so those components export no span, with no warning. Do not launch with `ctxflow-instrument`, or set `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=haystack`: call `init()` and `HaystackInstrumentor().instrument()` yourself, after the imports, as above.
- **A tool call of an `Agent` has no span.** The agent runs its tools itself, not through a component, so the instrumentor makes none. Decorate each tool function with `ctxflow_otel.tool(name)` (see [Tool calls](#tool-calls)): put it under `create_tool_from_function` / `Tool(function=...)`, as in `@ctxflow_otel.tool("lookup_policy")` on `def lookup_policy(query: str) -> str`. ctxflow then lists the call in the turn, and a retriever called inside the tool is its child. Haystack gives the tool function only its arguments, not the id of the call, so the span has no call id.
- **Name the agent and the turn.** `Agent.run` carries no agent name. `with ctxflow_otel.conversation("conv-42", turn="support-bot"): agent.run(...)` opens the `invoke_agent support-bot` span around it, so the turn has that agent. The turn span ends with status `unset` (the success default of OpenTelemetry) unless you set it; ctxflow shows a finished turn with no error as `ok`.
- Text leaves as the app wrote it (prompts, answers, tool results, retrieved documents). To hide it set the `OPENINFERENCE_HIDE_*` variables.
- Streaming: `OpenAIChatGenerator` asks for token usage when you pass a `streaming_callback` (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)).

## Skipped instrumentors

OpenTelemetry skips an instrumentor whose declared dependencies do not match the installed libraries, and says so only in a low-level log line. With `ctxflow-instrument`, ctxflow logs a WARNING for each known AI instrumentor (OpenInference: LlamaIndex, MCP, OpenAI, Anthropic, LangChain) that is installed, whose library is installed too, and that did not run. The message names the instrumentor and the way out: fix the dependency, or set `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=<name>` to silence it.

## MCP

`pip install "ctxflow-otel[mcp]"` (mcp 1.24+ and 2.x). `init()` or `ctxflow-instrument` makes MCP carry the trace context and the baggage (identity) in `params._meta`, so a tool span on the server has the conversation of the client. Call `ctxflow_otel.mcp.instrument_mcp()` yourself with `attach()`.

- **mcp 2.x** creates its own spans (scope `mcp-python-sdk`): `MCP send tools/call <tool>` (client) and `tools/call <tool>` (server, `gen_ai.operation.name=execute_tool`). The SDK adds a middleware to every server connection that attaches the incoming baggage to the handler, and records the tool call on the server span: `gen_ai.tool.call.arguments` (the arguments as compact JSON) and `gen_ai.tool.call.result` (the text blocks of the result joined by a newline, or the JSON of the result if it has other blocks). The text leaves whole, as it is; ctxflow stores it or not according to the project's text setting. It is recorded where the tool runs: the server span is the tool call ctxflow reads, and the client span (`MCP send`) is not a tool call and carries no text. Binary results (image, audio, blob) become a placeholder such as `[image image/png 3000004 bytes]`, and an interim `input_required` result records no result. A server that does not run the SDK sends no tool text, whatever the client does, and the server needs mcp's span middleware in `server.middleware` (the default).
- **mcp 1.x** has no spans of its own. `openinference-instrumentation-mcp` propagates the context. The tool text comes from the instrumentation of the framework that calls the tool (OpenInference, Traceloop...).
- Stdio servers: `ctxflow_otel.mcp.child_env()` gives the child process its `OTEL_*` and `CTXFLOW_*` variables (it forwards secrets too: only for servers you trust).

## Ingestion (LlamaIndex)

`pip install "ctxflow-otel[llamaindex]"` (llama-index-core 0.14.x). Chunks get the ctxflow source identity and `ingest.*` spans, with no manual spans.

- **Level 0 (no code):** `init()` or `ctxflow-instrument` registers one dispatcher span handler when `llama_index.core` is imported (apps that never ingest never load it). It stamps every `NodeParser` output in `IngestionPipeline.run`, `run_transformations`, `VectorStoreIndex.from_documents` (with or without `transformations=`), `index.insert`, chained and hierarchical parsers, custom `NodeParser` subclasses and parsers built before `init()`. `pipeline.transformations` is never changed.
- **Direct vector store writes (level 0, no code):** if your app builds its own nodes and calls `vector_store.add(nodes)` / `async_add` (any `BasePydanticVectorStore`, also one imported after `init()`), each write emits one `ingest.upsert` span per source: ids and text hashes of the nodes that have an embedding, plus the `ctxflow.source_id`, `source_version`, `source_hash` (and `chunker_version`, `id_mode`, `embed_model`) the nodes already carry in their metadata. `source_id` falls back to `file_path` (relative to `CTXFLOW_SOURCE_ROOT`) or `ref_doc_id`, and the version to `source_version()` / `CTXFLOW_SOURCE_VERSION`; a version or hash the nodes do not have is left out (it is never taken from the batch). No span is added when the run's own `ingest.upsert` is open (`IngestionPipeline.run` with a `vector_store`; `arun`, a cache hit and `num_workers > 1` have none open, so the write is reported) or for a write nested in a reported one (`async_add` calling `add`). Set the C1 keys on your nodes yourself: nothing stamps nodes you do not get from a `NodeParser`.
- **Level 1 (one line):** `from ctxflow_otel.ingest.llamaindex import ctxflow_transformations`, then `IngestionPipeline(transformations=ctxflow_transformations([...]))`. It adds a picklable stage after each parser, so it also covers `arun` and `num_workers > 1`. Its settings are part of the pipeline cache key. With `num_workers > 1` the spans of the stage (`ingest.chunk`, and `ingest.embed` for the stages after it) are made in the worker processes and exported from there, with the run span as their parent; see "Worker processes" below. If both levels are on, nothing is stamped twice.

Each chunk carries `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version` and `id_mode` in its metadata, hidden from embedding models and LLMs (`excluded_*_metadata_keys` of the chunk; your Documents are not changed). Spans: `ingest.run`, `ingest.parse` (`load_documents`), `ingest.chunk`, `ingest.embed`, `ingest.upsert`; they hold ids, hashes and lengths, never text.

- `source_title` (optional): set `ctxflow.source_title` in the metadata of your Document (for example `"Política de vacaciones"` for `politicas/vacaciones.md`) to give the document a readable name. Non-empty text; anything else is ignored with a warning. It is hidden from embedding models and LLMs like the other keys, and it never changes an id, a hash or the chunker version. No title, no key.
- `source_id`: `ctxflow.source_id` metadata, else `file_path` relative to `CTXFLOW_SOURCE_ROOT`, else the document id (warning if it is random and ids are deterministic). Never an absolute path. `load_documents(root)` sets it (and `source_hash`, the sha256 of the file) for you.
- `source_version`: `ctxflow.source_version` metadata, else `with source_version("v2"):`, else `CTXFLOW_SOURCE_VERSION`, else the label `h:<12 hex>` of the content hash with a one-time warning. That fallback is not a corpus version label. Set the version explicitly.
- `CTXFLOW_DETERMINISTIC_IDS=on`: chunk ids are `uuid5(source_id | source_version | chunker_version | ordinal)`. With a stable document id (`load_documents`, or your own `id_`) the ordinal is `<doc_id>:<i>`, the chunk position inside that document, so inserting page by page, `num_workers > 1` and re-ingesting after one page changed never collide. With a random document id the ordinal is `h:<16 hex>` of the sha256 of the document text plus the page occurrence and position, so the ids follow the content. Chained parsers join their chunker versions with `/`; the chunker version also holds the parameters that change the chunks (chunk size and overlap, `chunk_sizes`, window and buffer sizes, breakpoint threshold, embedding model name). Every relationship is rewritten, so none dangles.

Deletes (level 0). `delete`, `adelete`, `delete_nodes` and `adelete_nodes` of every vector store class (also one imported after `init()`) give `ingest.delete` spans, so the chunks you delete or replace leave the index view. A call nested in another reported delete (`adelete` calling `delete`) adds none; a delete the pipeline makes for a docstore upsert is reported under the run.
- A store only receives a `ref_doc_id` or chunk ids, and one `ref_doc_id` is one LlamaIndex document while a `ctxflow.source_id` can cover several (for example one per PDF page). So the wrappers only name chunks, never a whole source. The SDK remembers, in the process, the chunk ids (with their `source_id` and `ref_doc_id`) of the chunks with an embedding that went through a vector store write. `delete(ref_doc_id)` emits the chunk ids it remembers for that document in `ctxflow.chunks.ids`; `delete_nodes(node_ids=...)` emits the ids it remembers. Both group by source id and carry `ctxflow.source_id` when it is known. A successful delete forgets those chunks.
- What it cannot name it does not report: no span, and one warning per kind of call. This covers a `ref_doc_id` or ids this process never wrote (a job that only deletes), `delete_nodes(filters=...)`, ids together with filters, and `clear()`/`aclear()` (the whole index). The `ref_doc_id` is never used as the source id. Report those with `delete_span`.
- The memory holds the most recent 100,000 chunk ids (and the documents they belong to); older ones count as unknown.


Limits:
- Level 0 does not cover `arun` (the run and embed spans appear, but no C1 and no ids), `num_workers > 1`, or `parser.get_nodes_from_documents(docs)` called directly (call `parser(docs)` instead). Use level 1 for `arun` and workers.
- Any `IngestionCache`, including the default in-memory one of each pipeline, keeps the chunks and the version of its first run at level 0. Use level 1 if the version changes while a cache lives.
- If both levels are on, the first one to stamp sets the id mode (a stage never turns deterministic ids back into default ones; it does upgrade default chunks to deterministic). A stage with an explicit version re-stamps chunks of another version, such as a cached output.
- `ingest.embed` is emitted only inside a run, a pipeline embed stage or an index insert/build.
- `ingest.parse` is a root span: `load_documents` runs before the pipeline.
- Only llama-index-core 0.14.x is tested.

### Worker processes

LlamaIndex (`IngestionPipeline.run(num_workers=N)` with level 1, and `arun`) and `unstructured-ingest` (`num_processes=N`) run part of the work in `multiprocessing` workers. Nothing changes in your code: the spans made there are exported by the worker itself.

- `spawn` and `forkserver` workers (LlamaIndex `run` always uses `spawn`; `spawn` is also the default on macOS; `forkserver` is the default on Linux from Python 3.14): the worker starts the SDK with `init()`, so it needs the same environment as the parent (`OTEL_*`, `CTXFLOW_*`; child processes inherit it). It sends each span when the span ends. A worker with `OTEL_SDK_DISABLED=true` or without a usable SDK still does its work, without spans.
- `fork` workers: they use the exporter of the parent, and flush it at the end of each task and when they exit.
- The workers join the trace of the run: each span has the run span among its ancestors. This needs the library to run inside `init()` (or `ctxflow-instrument`) of the parent. For LlamaIndex it needs the level 1 stage; level 0 sees only the parent process.
- A worker never slows the ingestion: a worker rebuilds its OTLP exporter from the environment with a 2 s timeout (and a fresh HTTP session), and after the first failed export (collector down) a worker drops its spans and does not try again. Those spans are lost.
- Limit: concurrent runs of the same pipeline object (several threads calling `run` on one `IngestionPipeline`) share the trace context held by its stages, so worker spans can attach to the wrong run. Use one pipeline object per concurrent run.
- A `pipeline()` block (ctxflow pipeline id and name) of the parent does not reach the workers: pass the id in the payload and open `pipeline(id)` there (see the SDK spec).
- If you build your own `TracerProvider` and call `attach()` instead of `init()`, a `spawn` worker still builds the ctxflow SDK from the environment (it has no access to your provider).

## When the source changed

An `ingest.parse` span carries `ctxflow.source_modified_at` when you say when the document changed in its source system, and only then. Give a timezone-aware `datetime` or an RFC 3339 string with offset (`Z` included). A leap second (`:60`) cannot be used. A naive `datetime` or any other value sends nothing and logs one warning; the ingestion goes on. The value is never part of a chunk id, a source version or a hash.

- `load_documents`: return the key from `file_metadata`, per file. It goes on the span and is not kept in the document metadata, whatever the reader of the file does with it.

```python
from pathlib import Path

from ctxflow_otel.ingest.llamaindex import load_documents

updated_at = {"handbook.md": "2026-01-02T03:04:05Z"}  # from your source system
load_documents(
    "docs",
    file_metadata=lambda path: {"ctxflow.source_modified_at": updated_at.get(Path(path).name)},
)
```

- `DoclingReader`: put the key in `extra_info`. It applies to every file of that call and is not kept in the document metadata.
- `partition*`, `DocumentConverter.convert` and any other read, the two above included: wrap the read of one document. `None` means unknown. A value from the metadata wins over the block.

```python
from ctxflow_otel.ingest.common import source_modified_at
from unstructured.partition.auto import partition

with source_modified_at("2026-01-02T03:04:05Z"):  # from your source system
    elements = partition(filename="docs/handbook.md")
```

Do not put `ctxflow.source_modified_at` in the metadata of a `Document` you build yourself: no span reads it there, and it goes into the embedded text and the vector store.

The block labels every document read inside it, so do not put it around a whole `convert_all`, `Pipeline.run` or directory unless they all changed at that moment. The `unstructured-ingest` pipeline has no per-file way to give it.

ctxflow never reads the modification time of the file on disk, and never takes a date that a loader read from the disk by itself (`last_modified_date` of `SimpleDirectoryReader`, `last_modified` of Unstructured elements): after a clone or a copy it is the time of the copy.

## Reporting deletions

For a store with no LlamaIndex vector store (Unstructured destinations, a database, a job that cleans up), report the deletion yourself with `delete_span(source, chunk_ids)`. It runs the block in an `ingest.delete` span: with chunk ids only those chunks leave the index, with an empty list the whole document named by `source.source_id` leaves it. Use the same `source_id` the upsert used.

```python
from ctxflow_otel.ingest import delete_span
from ctxflow_otel.ingest.common import ChunkSource

source = ChunkSource(source_id="docs/guide.md", source_version="v3", source_hash="")
with delete_span(source, []):  # the whole document
    index.delete_document("docs/guide.md")
with delete_span(source, ["a1", "a2"]):  # only these chunks
    index.delete_chunks(["a1", "a2"])
```

An error in the block marks the span as an error and propagates.

## Ingestion (Unstructured)

`pip install "ctxflow-otel[unstructured]"` (unstructured 0.27.x with `md`, unstructured-ingest 1.12.x). `init()` or `ctxflow-instrument` wraps the library when it is imported (`init()` imports nothing itself). Call `init()` before `from unstructured... import partition` or the old function stays, and before you create a `Pipeline`: `Pipeline.__init__` calls `set_tracer_provider`, so a Pipeline built first sends its spans to the library's provider, without ctxflow's processors. The library's own step spans (`partition`, `chunk`, `upload`...) reach your exporter too. Tested with md, txt and html.

- `partition` / `partition_*` -> `ingest.parse` (sha256 of the original file, source id, version, text length). `chunk_by_title`, `chunk_elements` and `partition(chunking_strategy=...)` -> `ingest.chunk`, one span per chunk call and source.
- `unstructured-ingest`: `Pipeline.run` -> `ingest.run`; chunk step -> `ingest.chunk`; embed step -> `ingest.embed` (with `ctxflow.embed_model`); destination write -> `ingest.upsert` (sync, async and batch uploaders). The source id is the connector's `rel_path` (extension kept).
- C1 is in each chunk's `ElementMetadata` as the ad-hoc keys `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version`, `id_mode`. They survive `elements_to_json`, `elements_from_dicts` and the pipeline's ndjson/json files. A stager that flattens elements into rows (SQL, vector stores) keeps them as top-level `ctxflow.*` fields when the destination accepts extra fields; a destination with a fixed table schema drops those it has no column for.
- `source_id`: from the parse step, else `file_directory/filename` relative to `CTXFLOW_SOURCE_ROOT`, else the bare file name (set `CTXFLOW_SOURCE_ROOT`). `source_version`: `with source_version("v2"):` / `CTXFLOW_SOURCE_VERSION`, else the connector's `data_source.version`, else `h:<12 hex>` of the file hash.
- Ids: with `CTXFLOW_DETERMINISTIC_IDS=on`, `chunk_id = uuid5(source_id | source_version | chunker_version | <base>:<i>)`. `i` is the position among the chunks of one chunk call and source. `base` is `h:<16 hex>` of the sha256 of the first input element id when it is content-derived (partition ids hash filename, text, page and position), else `h:<16 hex>` of the sha256 of the input texts. A source chunked in several calls gets distinct ids, and the same inputs give the same ids. The ids are applied again after the library's own re-hash. Off: the library's ids stay and `id_mode=default` is recorded.
  - Why: `chunk_by_title` returns random ids, and the library's re-hash uses only the bare file name, text and position, so `a/x.md` and `b/x.md` with the same text collide.
  - In the pipeline, the destination's primary key is the library's own (a uuid5 of the element id), not the C2 id. The C2 id lives in `element_id` (and in the spans). Join on `element_id`.
  - Chunker version: `unstructured-<by_title|basic>-<10 hex>` of the effective options (library defaults resolved), the same for the direct call and the pipeline.

Limits:
- A chunk call over several documents is split per source (each chunked alone), so its output differs from the library's even with ids off.
- `unstructured-ingest` builds its own gRPC OTLP exporter whenever `OTEL_EXPORTER_OTLP_ENDPOINT` (or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`) is set, so `Pipeline(...)` fails with `ModuleNotFoundError` unless `opentelemetry-exporter-otlp-proto-grpc` is installed. Install it next to `ctxflow-otel[unstructured]` when you export with an endpoint.
- With `num_processes > 1` the spans of the steps (`ingest.parse`, `ingest.chunk`, `ingest.embed`, `ingest.upsert`) are made in the worker processes and exported from there, below the run span, for every start method; see "Worker processes" below.
- Chunk strategies the pipeline does not run locally (`by_page`, `by_similarity`, API chunking) get no C1 and keep the library's ids; `ingest.upsert` then has no `id_mode`.
- Not covered: the Unstructured API (`partition_by_api`, `chunk_by_api`). The pipeline does not propagate deletions: report them with `delete_span` (see "Reporting deletions").
- ctxflow does not change the library's own usage telemetry: set `DO_NOT_TRACK` / `SCARF_NO_ANALYTICS` yourself.
- Elements built by hand have no filename: source id is the label `h:<12 hex>` of the hash of their text (it changes with the content: give a filename).

## Ingestion (Docling)

`pip install "ctxflow-otel[docling]"` (docling 2.150+, tested on 2.151.1). `init()` or `ctxflow-instrument` wraps, when Docling is imported, the public `DocumentConverter.convert_all` (`convert` calls it) and, if `llama-index-readers-docling` is installed, `DoclingReader.lazy_load_data`.

- Each converted file gets an `ingest.parse` span: `ctxflow.source_id` (path relative to `CTXFLOW_SOURCE_ROOT`, extension kept; outside the root the label `h:<12 hex>` of the file hash with a one-time warning), `ctxflow.source_hash` (sha256 of the ORIGINAL file bytes, not of the converted text) and `ctxflow.parse.chars` (length of the Markdown export; size only). A failed conversion marks the span as an error.
- With `DoclingReader` (markdown or JSON export) each Document gets `ctxflow.source_id` and `ctxflow.source_hash` in its metadata (hidden from embeddings and LLMs; your `extra_info` wins) and, if its id is random and the source id is a root-relative path, that path as its id. The LlamaIndex extra then stamps the chunks of `DoclingNodeParser` with the hash of the original file and, with `CTXFLOW_DETERMINISTIC_IDS=on`, stable ids. The chunker version is `llamaindex-docling-<chunker kind>-<hash>` (hash of `max_tokens`, tokenizer model, `merge_peers`... of the Docling chunker), joined with `/` to other parsers in a chain.

Limits:
- Without LlamaIndex nothing stamps the chunks of `HybridChunker` or other Docling chunkers: only `ingest.parse` is emitted. `ctxflow_otel.ingest.docling.source_metadata(path)` returns the C1 keys for your own chunks.
- Sources that are URLs get the span without `source_id`/`source_hash`. `convert_string` and the pairing of results with sources inside ZIP archives are not covered.
- `ctxflow.parse.chars` counts the characters of the text items (not tables cells or the exact export length). ZIP archive members, and every result after the first one that does not match its source, get no identity.
- Local verification: Docling is in the uv group `docling` (`uv sync --all-packages --group docling`); the default `uv sync` and CI do not install it (it pulls torch).

Apache-2.0. Documentation: https://docs.ctxflow.sh. Release notes: `CHANGELOG.md` in the source distribution.
