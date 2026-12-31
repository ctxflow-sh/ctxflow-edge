# Changelog

All notable changes to `ctxflow-otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

Version aligned with the 0.8.2 release; no changes.

## [0.8.1] - 2026-12-31

### Added

- `source_modified_at_attributes(value)` in `ctxflow_otel.ingest.common`: `ctxflow.source_modified_at` as attributes, for a span you start yourself. Same rules as `source_modified_at()`.

## [0.8.0] - 2026-12-29

Requires `ctxflow-semconv>=0.8.0,<0.9`.

### Added

- **`prompt()`**: run a block with the live version of a prompt managed in ctxflow. A copy is fresh for 60 seconds. With several live versions, one conversation keeps one version. Without a copy the block takes `fallback`, or gets an error. The spans that start in the block carry `ctxflow.prompt.name` and `ctxflow.prompt.version`. The server must support prompt download.
- **`selection` helper**: wraps a reranker, a filter or any code between a search and the model, and records which items came in and which went out in one `retrieval.select` span. It writes ids, scores, text hashes and source keys, never the text of an item.
- LlamaIndex postprocessors are recorded as selection steps with no code. Opt out with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=ctxflow_llamaindex_select`.
- **Extra `ctxflow-otel[langchain]`**: a run of a LangChain agent, or of a LangGraph graph over messages, is one agent turn with its question and answer as plain text. `ctxflow-instrument` activates it; after `init()` or `attach()`, call `ctxflow_otel.langchain.instrument_langchain()`.
- Ingestion reads can say when the source changed (`ctxflow.source_modified_at`).

### Changed

- Text and attribute values are sent whole; the server sets the limits. There are no length checks on conversation, end-user, name, title and baggage values, and step lists are not cut at 2,000 items. MCP tool arguments and results are not cut at 64 KiB.
- When the SDK builds the tracer provider, it sets no limit on the number of span attributes. `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` and `OTEL_ATTRIBUTE_COUNT_LIMIT` still win.
- A LangChain agent whose middleware has a `before_agent` or `after_agent` hook is one turn; it was counted as two.
- `ctxflow-instrument` does not load another Haystack instrumentor when `ctxflow-haystack` is installed.

### Fixed

- The docstring of `delete_span` says what a delete without chunk ids does.

## [0.7.0] - 2026-12-21

Requires `ctxflow-semconv>=0.7.0,<0.8`. No breaking changes.

### Fixed

- The source distribution is built with `uv_build` 0.13, which writes the pax tar format that PyPI requires for new uploads (0.6.0 used GNU tar headers).

## [0.6.0] - 2026-12-15

Requires `ctxflow-semconv>=0.6.0,<0.7`. No breaking changes.

### Added

- `tool(name, call_id=None)`: a decorator or context manager that opens an `execute_tool <name>` span with the `ctxflow.tool.*` attributes, for frameworks whose tools emit no span of their own (for example a Haystack `Agent`). A failure is recorded on the span and raised again.
- `conversation(id, turn="agent")`: opens the `invoke_agent <agent>` turn span, the same span as `agent_turn` inside `conversation()`. The block gets the turn.
- `step(name, inputs=(), *, attempt=None, propagate=False)`: opens the same span as `pipeline(id, step=name)` inside a pipeline. Outside a pipeline it opens the span with no pipeline keys and logs a warning. It does not inherit `propagate`.
- LlamaIndex: `delete`, `adelete`, `delete_nodes` and `adelete_nodes` of every vector store class give `ingest.delete` spans for the chunks they remove. A delete the SDK cannot name gives no span and one warning; report it with `delete_span`.
- Spans of forked or spawned worker processes (multiprocessing, LlamaIndex and Unstructured worker pools) are exported before the worker exits, with a bounded timeout.
- README: how to use LangChain, LangGraph, Haystack, Pydantic AI, Google ADK, OpenLLMetry and Langfuse with ctxflow, the tested versions, and when streamed calls report token usage.

### Changed

- `conversation(id)` and `pipeline(id)` without a step also mark the span that is active when they are called. The first mark wins: a span that already belongs to another conversation or pipeline keeps its mark. A block that marks no span logs one warning per helper and per process.
- An exception in `pipeline(id)` before the first step is recorded on the marked active span (run id, ERROR status, `exception` event), so the run shows as failed with zero steps.

## [0.5.0] - 2026-12-12

Requires `ctxflow-semconv>=0.5.0,<0.6`. Breaking changes: `step()` is removed, `conversation()` loses arguments, and the SDK no longer writes the old attribute names. See the [migration note](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.5.0/docs/migration-span-wrappers.md).

### Added

- `pipeline(id, step=name, inputs=..., attempt=...)`: opens the span `step <name>`, carries the pipeline keys and the `ctxflow.step.*` attributes, and gives `.output(value, derived_from)` to the block. It replaces `step()`. Inside a `pipeline()` block with the same id it reopens that pipeline and keeps its name and parent.
- `propagate` option of `conversation()` and `pipeline()` (default `False`): with `True` the keys also go in the baggage, which travels in plain HTTP headers to every service the process calls.
- `conversation(end_user_id=...)`: the end user of the conversation (`ctxflow.end_user.id`).
- `ingest_span` and the ingest hooks write `ctxflow.ingest.operation` (`run`, `parse`, `chunk`, `embed`, `upsert`, `delete`); `ingest_operation(name)` returns the attribute for an `ingest.*` span name.
- `data_write_span` writes `ctxflow.data.operation` = `write`. Inside a `pipeline()` block, `data_write_span` and `ingest_span` also carry the pipeline id, name and parent.
- An error raised in a `conversation()` block or in a `pipeline()` block without a step is recorded on the active span (exception event, ERROR status) and still propagates. The `exception` event carries `ctxflow.conversation.id`, or `ctxflow.pipeline.id` (and the name, if set), so the error stays tied to its run.

### Changed

- Requires Python 3.11 or later (was 3.12).
- `conversation()` and `pipeline()` open no span: they mark the spans started in the block with `ctxflow.conversation.id`, `ctxflow.end_user.id`, `ctxflow.conversation.title` and the `ctxflow.pipeline.*` keys. A turn (`agent_turn`) or a step starts a trace when no span is active, and is a child of the active span otherwise.
- The baggage is off by default (it was always on). The marks stay in the process-local context and reach the backend with the spans; pass `propagate=True` for a service you call to see them. A block with `propagate=False` removes the baggage keys of its own kind for the duration of the block.
- A `conversation()` with the id of the enclosing conversation reopens it and keeps its title and end user; another id inherits nothing. The local mark replaces the baggage keys of the conversation as a whole.
- The identity processor never overwrites a key the span already has at start.
- The SDK writes only `ctxflow.*` keys. `agent_turn` writes `ctxflow.agent.operation` = `invoke` and `ctxflow.agent.name`, in place of `gen_ai.operation.name` = `invoke_agent` and `gen_ai.agent.name`. The span name stays `invoke_agent <agent>`.
- `ingest.delete_span`: with chunk ids only those chunks are deleted; without chunk ids the whole document is.

### Removed

- `step()` and `Step`. Upgrade: replace `step(name, inputs=..., attempt=...)` by `pipeline(id, step=name, inputs=..., attempt=...)`; the id is required.
- `conversation()` arguments `turn` and `session_id`; `user_id` is now `end_user_id`. The turn index has no key any more (it is the rank of the turn by start time in the conversation) and the session id was a second name of the conversation id.
- The baggage keys `session.id`, `gen_ai.conversation.id`, `user.id` and `ctxflow.turn` are no longer copied to spans by the identity processor. Upgrade: read `ctxflow.conversation.id` and `ctxflow.end_user.id` (and drop any reader of `ctxflow.turn`, `gen_ai.operation.name` = `invoke_agent` and `gen_ai.agent.name` written by `agent_turn`).
- Upgrade for the marks: code that relied on `conversation()` or `pipeline()` opening a span, or on the baggage reaching other services, must open its own span and pass `propagate=True`.

## [0.3.1] - 2026-12-05

### Added

- `agent_turn`: the object returned by `with`/`async with` has `set_input(text)` and `set_output(text)`, which set `input.value` and `output.value` (the question and the answer of the turn, plain text) on the span. They raise `RuntimeError` outside the block and `ValueError` for a non-string.

### Changed

- `conversation(title=...)` trims the title (it is free text) instead of raising when it has surrounding white space. An empty title (after trimming) or one longer than 256 characters still raises `ValueError`. The ids and the other keys stay strict.
- The installed version of `ctxflow-otel` is read once, not on every span. `agent_turn`, `step` and the other scopes no longer read package metadata on the caller's thread or event loop.

### Fixed

- One parse, one `ingest.parse`: the Unstructured extra no longer opens a second `ingest.parse` when `partition*` runs inside an `ingest.parse` span that the app (or another extra) already opened. It joins that span, leaves its attributes as they are, and still writes the C1 keys into the returned elements. `ctxflow_otel.ingest.common.open_parse_span()` returns the open span.

## [0.3.0] - 2026-12-04

Requires `ctxflow-semconv>=0.3.0,<0.4`.

### Added

- `pipeline(id, name=None, parent=None)`: puts the pipeline id, name and parent in the baggage for a block (`with` and `async with`). `step(name, inputs, attempt=)`: a span `step <name>` with artifacts in and out (`with` and `async with`), with `s.output(value, derived_from)`. `artifact(kind, id, hash)`, and the pure helpers `step_attributes()` and `plain_value_id()` (text of more than 256 characters is identified by its `content_hash`, bytes by their `source_hash`). Up to 2000 entries per list (`MAX_STEP_ITEMS`); more are left out and `ctxflow.step.truncated` is set.
- `agent_turn(agent)`: runs a block (`with` and `async with`) as one `invoke_agent <agent>` span, the same span as the PHP `agentTurn()`. `chunk_id` is exported from `ctxflow_otel`. `ctxflow_otel.ingest.delete_span(source, chunk_ids)`: an `ingest.delete` span with the C1 identity of the document and `ctxflow.chunks.ids`.

### Changed

- `IdentityProcessor` copies every key of `BAGGAGE_KEYS` (the identity keys and the pipeline keys). `IDENTITY_STRING_KEYS` keeps its value.
- Docstrings of the ingestion extras say that `ingest.embed` has no `ctxflow.chunks.ids` in LlamaIndex and Docling (the embedding call receives texts, not nodes) and that a span the app starts inside a parser does not nest under `ingest.chunk`.
- Mixed fleets: a service on an SDK older than 0.3 does not copy the `ctxflow.pipeline.*` baggage keys, so its spans lose the pipeline (no error). A receiver on an older semconv drops the `ctxflow.pipeline.*` and `ctxflow.step.*` keys: update the receiver before the SDKs.

## [0.2.5] - 2026-12-02

### Changed

- `declare_data_read` and `declare_data_operation` log one warning on the `ctxflow_otel.data_read` logger (once per helper) when they write nothing because there is no active span or it is not recording (it ended or was sampled out). The output is the same as before.

## [0.2.4] - 2026-12-02

### Added

- `data_operation(operation)` and `declare_data_operation(operation)`: declare what a tool or a call does to the client system (`read`, `write`, `update` or `delete`) as `ctxflow.data.operation`. `data_operation` returns the attribute; `declare_data_operation` writes it on the current span. A value outside the four gives no attributes, never an error.

- `data_write(source, ids, versions=None)` and `data_write_span(...)`: declare the records an app or an ETL wrote (table or endpoint, ids, new versions; never the content) as the `ctxflow.data.*` attributes of one `data.write` span. `data_write` is a pure function that returns the attributes; `data_write_span` runs a block inside the span. Same rules as `data_read` for ids and versions.

- `data_read(kind, source, ids, versions=None, *, status=None, row_count=None, truncated=None, title=None)` and `declare_data_read(...)`: declare the records a tool returned (table or endpoint, ids, versions; never the content) as the `ctxflow.data.*` attributes. `data_read` is a pure function that returns them; `declare_data_read` writes them on the current span. An id or version that is not text or an integer becomes `""` in its position; invalid optional values are left out; an empty `source` gives no attributes. Ids leave as the app declares them: pass a surrogate id if a key is personal data.

- `conversation(..., title="...")`: optional readable title of the conversation, set as `ctxflow.conversation.title` on every span started inside the block (a nested block with the same conversation id inherits it, one with another id starts without a title, and an inner title wins). It is kept in a process-local context key and never put in the baggage, so it is not sent to other services. A title that is empty, has surrounding whitespace or is longer than 256 characters raises `ValueError`; the identity processor skips an invalid one with a single warning.

- Ingestion: optional document title. `ChunkSource` has a `title` field; `chunk_metadata` and `ingest_span` add `ctxflow.source_title` when it is valid (text of 1 to 256 characters once trimmed). The LlamaIndex, Unstructured and Docling extras read `ctxflow.source_title` from the metadata (chunk first, then document, as for `source_id`), hide it from embedding models and LLMs, and put it on the `ingest.chunk` and `ingest.upsert` spans. `docling.source_metadata(path, title=...)` adds it. An invalid value is ignored with one warning. The title is not part of any chunk id, hash or chunker version: a document without a title produces exactly the same metadata, spans, ids and embeddings as before.

## [0.2.3] - 2026-11-30

### Changed

- Package page on PyPI: a summary that says what the SDK is for, more keywords, and `Source` and `Issues` links to the repository.
- README: links to "What is sent" in the docs instead of internal references.

## [0.2.2] - 2026-11-29

### Fixed

- **LlamaIndex with Gemini: no more `AttributeError: 'list' object has no attribute 'get'` from the OpenInference handler.** `openinference-instrumentation-llama-index` (4.7.11, the latest) reads `usage_metadata.prompt_tokens_details` as an OpenAI mapping, but `llama-index-llms-google-genai` puts a list of per-modality counts there. Every `LLMChatEndEvent` logged an error and the counts after that line (reasoning tokens, cache read, thought tokens in the completion count) were lost. `instrument_llamaindex()` now wraps the handler's `_get_token_counts_impl` so a list or tuple of details reads as absent; OpenAI and Anthropic shapes are unchanged.
- **Direct vector store writes are reported as index writes.** An app that builds its own nodes and writes them with `vector_store.add` / `async_add` (no `NodeParser` call) showed "Index writes: silent". The LlamaIndex ingestion extra now wraps `add` and `async_add` of every `BasePydanticVectorStore` subclass (also those imported after `init()`) and emits one `ingest.upsert` span per source, with chunk ids, text hashes and the `ctxflow.source_*` keys the nodes already carry (the ambient `source_version()` counts). A key a node does not have is left out, never computed from the batch: the core completes it from the `ingest.chunk` span. A write does not add a span when the run's own `ingest.upsert` is open (`IngestionPipeline.run` with a `vector_store`; not under `arun`, a cache hit or `num_workers > 1`, where the write is reported) or when it is nested in a reported write (`async_add` calling `add`, also through `run_in_executor`). An `IngestionPipeline` without a `vector_store` no longer emits an `ingest.upsert`: it writes nothing.

### Added

- `ctxflow-otel check` warns when the API key is for a Development or Staging environment (`environment.kind` of `GET /v1/whoami`), and says to create a key in the project's Production environment for production data. A Production or custom environment, or a core that does not send `kind`, gives no warning; the exit code does not change.

### Removed

- **Context usage judgement.** ctxflow no longer judges whether the answer used a retrieved chunk (the lexical overlap score was unreliable with paraphrase, summaries and other languages). The core states that a chunk was delivered to the model (retrieved in the turn). `ctxflow_otel.usage` (`UsageProcessor`, the scorer, the `ctxflow.usage` span) and `ctxflow_otel.distro.usage_processors` are gone; `init()`, `attach()` and `ctxflow-instrument` no longer install a usage processor.
- `CTXFLOW_USAGE`, `CTXFLOW_USAGE_THRESHOLD` and `CTXFLOW_USAGE_RETRIEVAL_TOOLS`, and the `usage`, `usage_threshold` and `usage_retrieval_tools` fields of `Config`. If one of the variables is set, the SDK logs one warning that it has no effect since 0.2.2 and goes on. `ctxflow-otel check` no longer prints `config: usage on|off`.

### Compatibility

- Apps that still run an older SDK keep emitting `ctxflow.usage` spans; the core accepts and ignores them.

## [0.2.1] - 2026-11-29

### Changed

- **Usage: the answer of a LlamaIndex workflow root.** A root `output.value` that is the `StopEvent(...)` repr written by the OpenInference LlamaIndex instrumentor (scope `openinference.instrumentation.llama_index`, kind CHAIN) is no longer taken as the answer: the last model span's output is used, as with a JSON root. Other roots, CHAIN ones included, keep their plain-text answer. Same rule in the Python SDK and the collector's usage processor.

### Added

- **LlamaIndex agent, LLM and tool spans.** The `[llamaindex]` extra now installs `openinference-instrumentation-llama-index`, and `ctxflow-instrument` (not `init()`, so a `LlamaIndexInstrumentor().instrument(config=...)` of your own after `init()` is the one in effect) activates it when `llama-index-core` is installed (`ctxflow_otel.llamaindex.instrument_llamaindex()`); the extra now requires `llama-index-core>=0.14.19`. Under `ctxflow-instrument` your own `instrument(config=...)` call has no effect (it already runs): hide text with `OPENINFERENCE_HIDE_*`, or disable `llama_index` with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` and call it yourself, with `skip_dep_check` and a `TraceConfig` that always hides embedding text and vectors. Before, OpenTelemetry skipped the stock entry point (it declares `llama-index-multi-modal-llms-openai`, which a normal app does not install) and no LlamaIndex span left the process. Opt out with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=llama_index`; hide more with `OPENINFERENCE_HIDE_*`.
- **A WARNING when a known AI instrumentor is installed but skipped** (OpenInference LlamaIndex, MCP, OpenAI, Anthropic, LangChain): it names the instrumentor and the fix. It runs after `ctxflow-instrument` loads the instrumentors and honours `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS`.
- `ctxflow-otel check` shows which project and environment the API key targets and when data last arrived there (`GET /v1/whoami` of the core). An older core (404) gives a warning, never a failure.
- mcp 2.x: the server span of `tools/call` (the `execute_tool` span) carries `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result`, so the tool input and result reach ctxflow. A second server middleware, just inside the MCP span middleware, records them. mcp 1.x is unchanged.
- The resource carries `ctxflow.semconv.version` (the version of `ctxflow-semconv`, the contract the SDK writes) next to `telemetry.distro.*`, with the same precedence: it wins over `OTEL_RESOURCE_ATTRIBUTES` and is set only when the SDK creates the provider.

## [0.2.0] - 2026-11-26

First release. Requires Python 3.12+ and `ctxflow-semconv>=0.2,<0.3`.

### Added

- **Three integration levels** with one code path (`CtxflowConfigurator`): `ctxflow-instrument python app.py` (OpenTelemetry distro and configurator, no code), `init()` (one line) and `attach(provider)` (processors only, for a provider you own). Identity from baggage on every span (`IdentityProcessor`) and the `conversation()` helper. The `[mcp]` extra (`mcp>=1.24,<3`, `openinference-instrumentation-mcp>=2,<3`) propagates trace context and baggage in MCP `params._meta` with the MCP Python SDK 1.x and 2.x, exactly once. mcp 2.x propagates natively and creates its own client and server spans: `instrument_mcp()` detects it (`ctxflow_otel.mcp.native_propagation()`), does not apply the openinference instrumentation, and adds a server middleware that attaches the incoming baggage to the handler, so spans in tool handlers carry the conversation identity. With mcp 1.x nothing changes. `ctxflow-instrument` does the same through its configurator, and the distro skips the openinference entry point `mcp` when the SDK is 2.x. With mcp 1.x, `instrument_mcp()` logs a warning and returns False if `openinference-instrumentation-mcp` reports a dependency conflict.
- **No custody.** Prompts, answers, chunk text, tool results and exceptions leave as the app wrote them; chunk ids leave as the vector store holds them and content hashes are plain sha256 (no key, no `k:<key id>:` values). If your data must not leave your network, run ctxflow self-hosted. `CTXFLOW_CUSTODY` and `CTXFLOW_HMAC_KEY` are ignored, with one warning per process. The exporter is `ctxflow_otel.export.ItemIdentityExporter`: it adds the read-side item identity to retrieval spans and passes everything else as it is.
- **Usage analytics in the SDK:** `UsageProcessor` scores each turn when its local root span ends (`lexical-overlap-v1`, threshold 0.2, `CTXFLOW_USAGE_THRESHOLD`) from the answer and the retrieved items' text, and emits a `ctxflow.usage` span with ids and scores only. Items come from retriever spans (OpenInference, OTel GenAI) and from the result of a marked retrieval tool call (`ctxflow.retrieval.tool` or `CTXFLOW_USAGE_RETRIEVAL_TOOLS`, a JSON list of `{id, text}`). It runs off the app thread, is fork-safe, and is installed unless `CTXFLOW_USAGE=off`. Public pure modules `ctxflow_otel.usage.score`, `.extract` and `.evaluate`, pinned by the conformance vectors of `ctxflow-semconv`.
- **Read-side item identity:** a retrieval span gets `ctxflow.retrieval.item_ids`, `item_hashes` and `item_verifiable`, measured before any reranker or compressor. The text hash (`ctxflow_otel.text`) normalizes with Unicode NFC, one space per whitespace run and trim.
- **Ingestion extras** `[llamaindex]`, `[docling]` and `[unstructured]`: `ingest.*` spans, C1 chunk metadata (`source_id`, `source_version`, `source_hash` of the original bytes, `chunker_version`, `id_mode`), `ctxflow.chunks.ids` and `ctxflow.chunks.text_hashes` (the same hash as the read side), and deterministic chunk ids with `CTXFLOW_DETERMINISTIC_IDS=on` (a random document id is made content-addressed by the sha256 of its text). Helpers `ctxflow_otel.source_hash(data)` and `ctxflow_otel.content_hash(text)` (plain sha256).
- **`ctxflow-otel check`** (also `python -m ctxflow_otel check`): checks one host's setup, one line per check, exit code 1 if any failed: the `CTXFLOW_*` config; the OTLP traces endpoint (with its headers and TLS files) is the core and accepts the key, or another endpoint (your collector) accepts an empty OTLP request; with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`, the core accepts the collector's key. Redirects are never followed, each probe has a 10 s deadline and sends a `ctxflow-otel/<version>` user agent.

### Notes

- Pre-release builds had a separate edge worker (`ctxflow-edge-worker`: usage service, observers, signed adapters, `check`). It is retired and not part of any release: usage is scored by this SDK and by the collector, and `check` is the command above.
