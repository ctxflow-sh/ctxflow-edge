# @ctxflow/otel

ctxflow for Node.js and TypeScript: a thin OpenTelemetry distribution. It reads `CTXFLOW_*`, puts the conversation, the user and the pipeline on every span, declares itself in the resource and exports the spans to ctxflow over OTLP/HTTP protobuf. It does no hashing or masking: text and ids leave as the app wrote them, and the core computes the rest. The behaviour is the one of the [SDK specification](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.8.2/docs/sdk-spec.md), the same as the Python SDK `ctxflow-otel`.

Requires Node.js 22.15 or later (the OpenTelemetry JS 2.x packages need it) and `@opentelemetry/api` 1.10 (a peer dependency). Apache-2.0.

## Use it

Zero code (the SDK starts before your app and flushes at exit):

```sh
npm install @ctxflow/otel
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318   # the collector, or the core URL; the SDK adds /v1/traces
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"   # the collector token (or the project key for the core)
node --import @ctxflow/otel/register app.js
```

With the core directly, add `OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<api key>"`.

Or in code:

```ts
import { conversation, init } from "@ctxflow/otel";

const sdk = init(); // idempotent; reads CTXFLOW_* and OTEL_*

await conversation("conv-1", { endUserId: "u1" }, async () => {
  // every span started in here, also after an await, carries the identity
});

await sdk.shutdown(); // flush the batch before the process exits
```

`conversation(id, options?, fn)` runs `fn` and marks the active span (if any) and every span started inside with the conversation (it opens no span), and returns what `fn` returns. The first mark wins: a span that already belongs to another conversation keeps its id. A block that marks no span logs one warning per process. By default the marks are in the process-local context only: this process's spans carry them and they reach the backend with the spans. `{ propagate: true }` also puts the id and the end user in the baggage, so they travel to the services you call. The baggage travels in plain HTTP headers to every service the process calls, third parties too; the backend resolves the marks per trace from the spans, so downstream spans do not need them. A block with the id of the enclosing conversation (this process's mark, else the incoming baggage) reopens it: it keeps the outer title and end user unless it passes its own. A block with another id inherits nothing, so no user is attributed to another conversation. The conversation keys of the baggage around the block never leak inside. An error in `fn` is recorded on the active span, if any (no span is opened), with `ctxflow.conversation.id` on the `exception` event, and rethrown. A turn (`agentTurn`) opens a span: without an active span it starts a trace, so two turns are two traces with the same conversation id; inside an active span (for example an HTTP request) it is that span's child. Values must be non-empty, without surrounding white space. A bad value throws a `TypeError` that names the argument. `init()` throws on `OTEL_SDK_DISABLED=true` and on `OTEL_CONFIG_FILE`, and warns when `OTEL_PROPAGATORS` has no `baggage`. Export errors (core down, wrong key) are logged, never thrown into your code; `shutdown()` rejects when the last export fails.

Optional title: `conversation("conv-42", { title: "Alta de empleado" }, fn)` also sets `ctxflow.conversation.title` on every span inside (trimmed; empty after trimming throws `TypeError`). The title is not baggage: it stays in the process and is not sent to other services. A nested call with the same id inherits it (and the end user), one with another id starts without either, and an inner `title` wins.

Agent turn: `agentTurn("support-bot", (turn) => { turn.setInput(question); ...; turn.setOutput(answer); })` runs the function as one turn, an `invoke_agent support-bot` span. The short form is `conversation("conv-42", { turn: "support-bot" }, (turn) => { ... })`: it opens the same span inside the conversation. `setInput` and `setOutput` set `input.value` and `output.value` as plain text (a non-string throws `TypeError`); a function without parameter works too.

Tool call: `tool("lookup_policy", { callId }, fn)` runs `fn` as one tool call, for a tool that no instrumentation traces: an `execute_tool lookup_policy` span with `ctxflow.tool.kind` `tool`, `ctxflow.tool.name` and, if you pass it, `ctxflow.tool.call_id` (the id the model gave to the call). It returns what `fn` returns (a promise too: the span ends when it settles). The status stays unset when `fn` returns (ctxflow shows a finished span with no error as ok); an error is recorded (exception event, `error.type`, ERROR status) and rethrown unchanged. `name` and `callId` are non-empty and trimmed, else `TypeError`.

Data processing: a pipeline groups the steps of one run of a job; a step is one named unit of work with artifacts in and out, which link it to the conversations that read its output.

```ts
import { artifact, chunkId, pipeline, step } from "@ctxflow/otel";

await pipeline("sync-2026-12-03", { name: "crm-sync" }, async () => {
  const doc = artifact("document", "crm/42", { hash: "v7" });
  await step("split", { inputs: [doc] }, async (run) => {
    run.output(artifact("chunk", chunkId("crm/42", "v7", "splitter-1", 0)), { derivedFrom: [doc] });
  });
});
```

`pipeline(id, fn)` marks the active span (if any) and every span started inside with `ctxflow.pipeline.id` (and the name and the parent) and opens no span (`run.span` is `undefined`). The first mark wins, and a block that marks no span logs one warning per process. `step(name, { inputs, attempt, propagate }, fn)` opens the step span of the pipeline around it: `step <name>`, with the inputs when it starts and the outputs when it ends, and `fn` gets `run.span` and `run.output(...)`; `pipeline(id, { step: name }, fn)` opens the same span. Outside a pipeline, `step()` opens the span with no pipeline keys and logs one warning. It does not inherit `propagate` from the pipeline: pass it to put the keys in the baggage. The span ends when `fn` settles and marks an error. In `pipeline()`, the same id as the block around it reopens that pipeline. Without an active span a step starts a trace, so the steps of a pipeline are separate traces that share the pipeline id. `inputs` and `attempt` need `step` in `pipeline()`. Its keys are process-local by default; `{ propagate: true }` also puts them in the baggage (same warning), and the block does not inherit an outer pipeline. Without `step`, an error is recorded on the active span, if any: it has the run mark, the ERROR status and the `exception` event, so a job that fails before its first step shows as a failed run with no steps. `dataWriteSpan` inside a `pipeline` block adds its id, name and parent. See [section 4.8 of the SDK specification](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.8.2/docs/sdk-spec.md).

`init()` also throws `ProviderConflictError` when another tracer provider is already registered: an OpenTelemetry JS provider takes no processors after it is built, so call `init()` first, or add `new IdentityProcessor()` as the first span processor of your own provider. The zero-code entry (`--import`) never stops the app: on any error of `init()` (that conflict) it logs one warning and lets the app run without ctxflow, and it does nothing at all with `OTEL_SDK_DISABLED=true`. `init()` in code throws.

Flush: `--import` flushes when the event loop drains and on `SIGTERM` or `SIGINT` (when the app has no handler of its own; the signal then takes its default effect). `process.exit()` and an uncaught crash lose the last batch: `await shutdown()` (exported) or `sdk.shutdown()` before calling it. Export errors are shown as warnings of the OpenTelemetry diagnostics logger (set `OTEL_LOG_LEVEL` or your own logger to change that). `OTEL_BSP_*` and `OTEL_TRACES_EXPORTER` (`none`, `console`) are honoured.


## Prompts

`prompt()` runs a function with the live version of a prompt that you manage in ctxflow. Your ctxflow server has to support prompt download.

```ts
import { conversation, init, prompt } from "@ctxflow/otel";
import { trace } from "@opentelemetry/api";

const sdk = init();
const tracer = trace.getTracer("my-app");

await conversation("conv-42", () =>
  prompt("support-answer", { fallback: "You answer questions about {{product}}." }, (p) =>
    tracer.startActiveSpan("chat", { attributes: { "gen_ai.operation.name": "chat" } }, (span) => {
      const system = p.render({ product: "Acme" }); // call your model here
      span.end();
    }),
  ),
);

await sdk.shutdown(); // flush the spans before the process exits
```

`p.text` is the text, `p.render(values)` fills its `{{name}}` variables (values are strings), and `p.version` is `null` with the fallback. The spans that start inside the function carry `ctxflow.prompt.name` and `ctxflow.prompt.version`. ctxflow shows the prompt of a turn from its model-call spans: an instrumentor makes them; a span that you make by hand needs `gen_ai.operation.name` (`chat`, `text_completion` or `generate_content`), as above. A prompt can have several live versions, each with a share of the conversations. One conversation keeps one version; without a conversation, pass the same `{ key }` to keep it.

The download uses `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` when both are set (set them if you export through a collector), else your OTLP traces endpoint and its `Authorization` header. The copy is fresh for 60 seconds, then refreshed in the background. Only the first use waits, 2 seconds at most. With no copy and a failed download, the block takes `fallback`, or rejects with an `Error` without one. Full rules: [SDK specification, section 4.11](https://github.com/ctxflow-sh/ctxflow-edge/blob/main/docs/sdk-spec.md#411-prompts-prompt).

The download always verifies the server certificate, also with `NODE_TLS_REJECT_UNAUTHORIZED=0`: for a private CA set `OTEL_EXPORTER_OTLP_CERTIFICATE`, or `NODE_EXTRA_CA_CERTS` when you use `CTXFLOW_CORE_ENDPOINT`.

For a streamed response, read the stream inside the function: its spans have the marks of the code that reads it.

## Record reads

A tool that returns records declares which ones, by id and version and never by content:

```ts
import { declareDataRead } from "@ctxflow/otel";

// inside the tool span
declareDataRead("sql", "client.customers", [row.id], [row.updatedAt.toISOString()]);
```

`dataRead(kind, source, ids, versions?, { status, rowCount, truncated, title })` is the pure function that returns the `ctxflow.data.*` attributes; `declareDataRead` writes them on the active span, which must be the tool's own span and not a child client span such as a database call. Called with no active span, or when the active span is not recording (it ended or was sampled out), it writes nothing and logs one `diag.warn` (once per process): call it inside the tool's execution, before the span ends. `kind` is `"sql"` or `"api"`; `source` is a table or an endpoint template (`GET /customers/{id}`); `versions` has the same order as `ids`. An aggregate has no primary key: pass `[]`. Invalid values are left out, never thrown (SDK specification, section 4.5).

Ids leave as you declare them. If a key is personal data (an email, a national id), pass a surrogate id instead.

## Record writes

An app or an ETL that writes records declares which ones, by id and new version and never by content. One `data.write` span carries the whole list:

```ts
import { dataWriteSpan } from "@ctxflow/otel";

const rows = await db.upsertCustomers(batch);
dataWriteSpan(
  "client.customers",
  rows.map((r) => r.id),
  rows.map((r) => r.updatedAt.toISOString()),
  () => undefined, // the span marks the write; start it after the write, with the new versions
);
```

`dataWrite(source, ids, versions?)` is the pure function that returns the `ctxflow.data.*` attributes; `dataWriteSpan(source, ids, versions, block)` runs `block` inside a `data.write` span with them. `versions` has the same order as `ids`. Invalid values are left out, never thrown (SDK specification, section 4.6).

Ids leave as you declare them. If a key is personal data (an email, a national id), pass a surrogate id instead. Only source, ids and versions leave, never the content of a record.

## Declared operation

A tool or a call can state what it does to the client system with one of `read`, `write`, `update` or `delete`. On a tool, inside the tool:

```ts
import { declareDataOperation } from "@ctxflow/otel";

declareDataOperation("update"); // the span of the tool
```

A call that the instrumentation cannot classify (for example a `POST /graphql` that only reads) needs the attribute on its own span. With `@opentelemetry/instrumentation-undici` (Node `fetch`), set it in the `requestHook`, which receives the span of the request:

```ts
import { dataOperation } from "@ctxflow/otel";
import { UndiciInstrumentation } from "@opentelemetry/instrumentation-undici";

new UndiciInstrumentation({
  requestHook: (span, request) => {
    if (request.method === "POST" && request.path === "/graphql") {
      span.setAttributes(dataOperation("read"));
    }
  },
});
```

`@opentelemetry/instrumentation-http` has a `requestHook` too.

`dataOperation(operation)` is the pure function that returns `{ "ctxflow.data.operation": operation }`; `declareDataOperation(operation)` writes it on the active span. A value that is not one of the four gives no attributes, never an error (SDK specification, section 4.7). The declaration belongs to the span that carries it: a tool states what the tool does and its child spans do not inherit it, and the receiver shows it next to what the calls of the tool do. To state the operation of one specific call, put it on that call's own span.

## When the source changed

Say when the document you read changed in its source system, and its `ingest.parse` span carries `ctxflow.source_modified_at`. Give a valid `Date` or an RFC 3339 string with offset (`Z` included). `null` or `undefined` means unknown. A leap second (`:60`), an invalid `Date`, a year outside 0001-9999, a date without offset or any other value sends nothing and logs one warning; your code goes on. The value is never part of a chunk id, a source version or a hash.

`sourceModifiedAt(value, fn)` applies to every span named `ingest.parse` that starts inside `fn` (sync or async), and returns what `fn` returns, so wrap the read of ONE document. A span that already has the key keeps its value.

```js
import { sourceModifiedAt } from "@ctxflow/otel";
import { trace } from "@opentelemetry/api";

const tracer = trace.getTracer("loader");
await sourceModifiedAt(file.updatedAt, () => // from your source system
  tracer.startActiveSpan("ingest.parse", async (span) => {
    try {
      return await parse(file);
    } finally {
      span.end();
    }
  }),
);
```

Without the block, give the attribute to the span: `tracer.startSpan("ingest.parse", { attributes: sourceModifiedAtAttributes(value) })`.

## Selection steps

Any step that receives retrieved items and passes on only some of them (a reranker, a decision model, a filter, a cut to a token budget) is wrapped once:

```ts
import { selection, selectionSpan } from "@ctxflow/otel";

type Chunk = { id: string; text: string };
const chunks: Chunk[] = [
  { id: "a", text: "Refunds take 5 days." },
  { id: "b", text: "Orders ship on Monday." },
];
const cut = (items: Chunk[]) => items.slice(0, 1);

const decide = selection("decision_model", (items: Chunk[], word: string) =>
  items.filter((chunk) => chunk.text.includes(word)),
);
// For items whose id has another name, add `key: (chunk) => chunk.ref` to the options.
const fit = selection("fit_prompt", { reason: "token budget" }, cut);
fit(decide(chunks, "Refunds"));

await selectionSpan("trim", { items: chunks, reason: "token budget" }, async (step) => {
  step.keep(cut(chunks));
});
```

`selection(name, options?, fn)` returns `fn` with the same type, `this`, arguments and result; it stays synchronous if `fn` is. What the step received is its first argument, what it kept is what it returns or resolves to. `selectionSpan(name, { items, ...options }, block)` is for a step that is not one call: `step.keep(...)` takes items or ids and adds up.

Each run is a `retrieval.select` span with `ctxflow.tool.kind` `select`, `ctxflow.selection.name`, the received items in `ctxflow.selection.input_*` and the kept ones in `ctxflow.retrieval.item_*`, with the marks of the conversation and pipeline around it.

- An item is an object with `nodeId`, `node_id`, `id_` or `id`, or a string or integer that is the id. `key` gives the id instead. A kept id that matches a received item carries that item's hash, score and metadata; when two received items share an id, it takes the last one.
- A bare value passed on that matches no received id or value depends on what the step received. If the step received items and none of them was a bare string or number (`null` and booleans do not count), a string is never an id: when its text hash matches a received item it is that item, with its id, score and metadata (the last one if several match), else it is sent with an empty id and only its hash; a number is an id. When the step received strings or numbers, or nothing, the value is an item like them, so it goes through `key`.
- A list of items has no list in it. A received, returned or kept value with an array among its entries sends no ids, with one `diag.warn`: for a step that returns more than its items, use `selectionSpan` and `keep()`.
- An entry `[document, score]` is an item (what LangChain.js `similaritySearchWithScore` returns): a list of exactly two, a number second and not a list first. Id, text and metadata come from the document, the score from the second member; `key` receives the entry as it is. It is the one list allowed among the entries. A pair that is passed on is read like its first member (the same matching, the same privacy rules), with the score of the pair. A whole value of exactly an object and a number is one pair, not a list of items: it sends no ids.
- A `null`, `undefined` or boolean entry has an empty id and hash, also with `key`.
- When the step received a value that is not a list of items (an iterator, a list of lists), a string passed on may be a text: without `key` it is sent with an empty id and only its hash.
- With `key`, a bare string is the text of the item: `key` gives only the id, and the hash of the string is always sent. A number has no text.
- A `{ node, score }` wrapper is an item too (the LlamaIndex `NodeWithScore`): when `node` is an object (not an array), id, text and metadata always come from it, also if the wrapper has an id of its own; the score, if any, comes from the wrapper. `key` receives the wrapper.
- A whole number is the id as its digits (`2` give `"2"`); any other number with a fraction is not an id. A `number` above 2^53−1 gives no id either, as it has lost digits: pass a string or a `bigint`. Of the text fields, the first that is not empty or blank is hashed. A numeric source key is sent as a string.
- Text never leaves as an id: without `key`, a bare string with a line break (LF, CR, VT, FF, FS, GS, RS, NEL, U+2028, U+2029) or more than 256 characters is taken as text. Its id is empty, only its hash is sent, and one `diag.warn` per process says to pass `key`. An id returned by `key` or read from an id field is sent as it is.
- The score is `score`; the scores of a list are sent only when every item has one.
- Text (`text`, `content`, `pageContent`, `page_content`) is only hashed, never sent. From `metadata`, only the source keys leave: `ctxflow.source_id`, `ctxflow.source_version`, `ctxflow.source_hash`, `ctxflow.chunker_version`, `ctxflow.embed_model`.
- `source: "crm"` says that the items are records of that data source (`ctxflow.data.source`). `reason` is a short label, never content.
- `keep([])`, or returning an empty array, sends an empty list: nothing was kept. Without `keep()`, or when the result is not an array, no item ids are sent and one `diag.warn` says so.
- An error of your code propagates unchanged and marks the span, with no item ids. An item that cannot be read never breaks the step: it keeps its place with an empty id and hash (not verifiable), and one `diag.warn` says so.

## Hashes

The SDK hashes nothing by itself. These helpers give you the same hashes as the Python SDK and the core, to set on your own spans. Plain sha256 (hex), no key.

```ts
import { chunkTextHashes, sourceHash, textHash } from "@ctxflow/otel";

sourceHash(fileBytes); // value of ctxflow.source_hash; a string is hashed as UTF-8
chunkTextHashes(chunks.map((c) => c.text)); // text hashes for ingest.upsert, same order as the chunk ids
textHash(item.text); // compare with the retrieval item_hashes
```

- `sourceHash(data)`: sha256 of the bytes of the original document, with no normalization. Use it for `ctxflow.source_hash`.
- `textHash(text)` (also `contentHash(text)`): sha256 of `normalizeText(text)`, or `null` if no text is left. `normalizeText` is Unicode NFC, each run of Unicode white space as one space, trimmed; case is kept. Use it to match the `item_hashes` of retrieval spans with the hashes you wrote on ingestion.
- `chunkTextHashes(texts)`: `textHash` of each chunk text of a write, `""` where there is none. Set it as the text hashes of `ingest.upsert`.
- `asId(value)`: a chunk id as the store holds it: a string as it is (no trimming), an integer (`number` or `bigint`) as its decimal digits, anything else `""` (also an integer `number` outside the safe range, as it has lost digits). In JavaScript a float with an integer value (`1.0`) is the integer `1`.

White space is Unicode `White_Space` (not `\s` or `trim()`, which differ), so the hashes match the other SDKs. A lone surrogate is hashed as U+FFFD here and as its own bytes in Python; valid text never has one.

## Wire your LLM library

The SDK does not wrap LLM libraries: it installs the OpenTelemetry pipeline, and the instrumentation of your library sends its spans through it. Call `init()` (or use `--import`) first. The tested libraries and versions are listed in the [repository README](https://github.com/ctxflow-sh/ctxflow-edge#supported-frameworks).

A streamed OpenAI-compatible chat completion reports token usage only when the request sets `stream_options: { include_usage: true }`; the SDK never adds it. What each library does is in [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls).

- **OpenInference.** Install the instrumentation of your library, for example `@arizeai/openinference-instrumentation-openai`. In ES modules, patch the class by hand: `new OpenAIInstrumentation().manuallyInstrument(OpenAI)`. Put the calls of a turn under one root span (for example of kind `AGENT`, made with `@arizeai/openinference-core` or the OpenTelemetry API, with `openinference.span.kind`), or use `agentTurn()`. See `examples/js`.
- **Vercel AI SDK.** AI SDK 7 (tested): install `@ai-sdk/otel` and call `registerTelemetry(new OpenTelemetry())` once at start-up, after `init()`; calls then emit OTel GenAI spans. See `examples/js-ai-sdk`. AI SDK 6 (tested): pass `experimental_telemetry: { isEnabled: true }` to each call; its spans carry mostly the `ai.*` attributes of that version, with a few OTel GenAI ones (model, response id, finish reasons, token counts) and no `gen_ai.operation.name`. Text: calls record prompts and answers by default; pass `telemetry: { recordInputs: false, recordOutputs: false }` (AI SDK 7) or `experimental_telemetry: { isEnabled: true, recordInputs: false, recordOutputs: false }` (AI SDK 6) to keep them out. The OpenAI chat models of `@ai-sdk/openai` ask for token usage on streamed requests themselves.
- **OpenLLMetry (Traceloop)** (tested with `@traceloop/instrumentation-openai` 0.27). Do not call `traceloop.initialize()`: it installs its own provider. Use the instrumentation packages (for example `@traceloop/instrumentation-openai`) and register them with `registerInstrumentations` from `@opentelemetry/instrumentation` after `init()`. In ES modules, also patch the client class by hand: `instrumentation.manuallyInstrument(OpenAI)`. Text: the instrumentation records prompts and answers by default; create it with `new OpenAIInstrumentation({ traceContent: false })` to keep them out. Streaming: in 0.27 the instrumentation does not read the token usage of a streamed chat from the chunks, so `include_usage` does not give a streamed call its tokens; with `enrichTokens: true` it sets an estimate counted by a local tokenizer instead. The instrumentation traces the model calls only: wrap each tool you run in `tool(name, { callId: call.id }, fn)` (see Tool call above), so the tool shows in the turn.
- **MCP.** `@arizeai/openinference-instrumentation-mcp` propagates the trace context and the baggage (so the identity) in MCP calls.

## Settings

The SDK reads `CTXFLOW_DETERMINISTIC_IDS` and, only in `prompt()`, `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`. `OTEL_*` variables are read by the OpenTelemetry SDK. `init()` sets no limit on the attributes of a span (the OpenTelemetry default is 128), unless you set `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` or `OTEL_ATTRIBUTE_COUNT_LIMIT`; a provider you build yourself keeps its own limits. The SDK sets `OTEL_TRACES_EXPORTER`, `OTEL_EXPORTER_OTLP_PROTOCOL`, `OTEL_METRICS_EXPORTER=none` and `OTEL_LOGS_EXPORTER=none` when you did not. See section 2 of the specification.

The resource has `service.name` (`unknown_service` when you set none, as in Python), your `OTEL_RESOURCE_ATTRIBUTES`, `telemetry.sdk.*`, `telemetry.distro.name` (`@ctxflow/otel`), `telemetry.distro.version` and `ctxflow.semconv.version`, and nothing else.

## Tests

`make test-js` runs all the conformance vector files; `make conformance-compare` plays the scenarios with the JS driver and compares them with the goldens.
