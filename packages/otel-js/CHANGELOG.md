# Changelog

All notable changes to `@ctxflow/otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

Version aligned with the 0.8.2 release; no changes.

## [0.8.1] - 2026-12-31

Requires `@ctxflow/semconv` 0.8.1.

### Added

- **`sourceModifiedAt(value, fn)`**: say when the document read inside `fn` changed in its source system. Every `ingest.parse` span that starts inside gets `ctxflow.source_modified_at`. `fn` can be sync or async.
- **`sourceModifiedAtAttributes(value)`**: the same value as attributes, to pass when you start the span yourself.
- The value is a valid `Date` or an RFC 3339 string with offset (`Z` included). Any other value sends nothing and logs one warning; the ingestion goes on. The rules are the same as in the Python SDK.

## [0.8.0] - 2026-12-29

Requires `@ctxflow/semconv` 0.8.0.

### Added

- **`prompt()`**: run a block with the live version of a prompt managed in ctxflow. A copy is fresh for 60 seconds. With several live versions, one conversation keeps one version. Without a copy the block takes `fallback`, or gets an error. The spans that start in the block carry `ctxflow.prompt.name` and `ctxflow.prompt.version`. The server must support prompt download.
- **`selection` helper**: wraps a reranker, a filter or any code between a search and the model, and records which items came in and which went out in one `retrieval.select` span. It writes ids, scores, text hashes and source keys, never the text of an item.

### Changed

- Text and attribute values are sent whole; the server sets the limits. There are no length checks on conversation, end-user, name, title and baggage values, and step lists are not cut at 2,000 items.
- When the SDK builds the tracer provider, it sets no limit on the number of span attributes. `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` and `OTEL_ATTRIBUTE_COUNT_LIMIT` still win.

## [0.7.0] - 2026-12-21

Version aligned with the 0.7.0 release; no changes.

## [0.6.0] - 2026-12-15

Requires `@ctxflow/semconv` 0.6.0. No breaking changes.

### Added

- `tool(name, [options], fn)`: opens an `execute_tool <name>` span with the `ctxflow.tool.*` attributes around `fn`, also for async functions. A failure is recorded on the span and thrown again.
- `conversation(id, { turn }, fn)` (`ConversationTurnOptions`): opens the `invoke_agent <agent>` turn span. `ConversationOptions` is unchanged.
- `step(name, [options], fn)` (`StepOptions`): opens the same span as `pipeline(id, { step })` inside a pipeline. Outside a pipeline it opens the span with no pipeline keys and logs a warning. It does not inherit `propagate`.
- README: Vercel AI SDK 7 and 6 and OpenLLMetry JS, with the tested versions.

### Changed

- `conversation(id)` and `pipeline(id)` without a step also mark the span that is active when they are called. The first mark wins. A block that marks no span logs one warning per helper and per process.
- An error in `pipeline(id)` before the first step is recorded on the marked active span, so the run shows as failed with zero steps.

## [0.5.0] - 2026-12-12

Requires `@ctxflow/semconv` 0.5.0. Breaking changes: `step()` is removed, `conversation()` options change, and the SDK no longer writes the old attribute names. See the [migration note](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.5.0/docs/migration-span-wrappers.md).

### Added

- `pipeline(id, { step, inputs, attempt, ... }, fn)`: with `step` it opens the span `step <name>` and gives `fn` a `PipelineRun` with `output(value, { derivedFrom })`. It replaces `step()`. Inside a `pipeline()` block with the same id it reopens that pipeline and keeps its name and parent.
- `propagate` option of `conversation()` and `pipeline()` (default `false`): with `true` the keys also go in the baggage, which travels in plain HTTP headers to every service the process calls.
- `conversation(id, { endUserId })`: the end user of the conversation (`ctxflow.end_user.id`).
- `dataWriteSpan` writes `ctxflow.data.operation` = `write`. Inside a `pipeline()` block it also carries the pipeline id, name and parent.
- An error thrown in a `conversation()` block or in a `pipeline()` block without a step is recorded on the active span (exception event, ERROR status) and rethrown. The `exception` event carries `ctxflow.conversation.id`, or `ctxflow.pipeline.id` (and the name, if set).

### Changed

- `conversation()` and `pipeline()` open no span: they mark the spans started in the block with the conversation and pipeline keys. `agentTurn` or a step starts a trace when no span is active, and is a child of the active span otherwise.
- The baggage is off by default (it was always on). The marks stay in the process-local context and reach the backend with the spans; pass `propagate: true` for a service you call to see them. A block with `propagate: false` removes the baggage keys of its own kind for the duration of the block.
- A `conversation()` with the id of the enclosing conversation reopens it and keeps its title and end user; another id inherits nothing. The local mark replaces the baggage keys of the conversation as a whole.
- The identity processor never overwrites a key the span already has at start.
- The SDK writes only `ctxflow.*` keys. `agentTurn` writes `ctxflow.agent.operation` = `invoke` and `ctxflow.agent.name`, in place of `gen_ai.operation.name` = `invoke_agent` and `gen_ai.agent.name`. The span name stays `invoke_agent <agent>`.

### Removed

- `step()`, `Step` and `StepOptions`. Upgrade: replace `step(name, { inputs }, fn)` by `pipeline(id, { step: name, inputs }, fn)`; the id is required.
- `conversation()` options `turn` and `sessionId`; `userId` is now `endUserId`. The turn index has no key any more (it is the rank of the turn by start time in the conversation).
- The exports `MAX_ATTRIBUTE_TURN` and `parseTurn`, and the copy of the baggage keys `session.id`, `gen_ai.conversation.id`, `user.id` and `ctxflow.turn` to spans. Upgrade: read `ctxflow.conversation.id` and `ctxflow.end_user.id`, and drop any reader of `ctxflow.turn`, `gen_ai.operation.name` = `invoke_agent` and `gen_ai.agent.name` written by `agentTurn`.
- Upgrade for the marks: code that relied on `conversation()` or `pipeline()` opening a span, or on the baggage reaching other services, must open its own span and pass `propagate: true`.

## [0.3.1] - 2026-12-05

### Added

- `agentTurn(agent, fn)`: `fn` receives the turn (`AgentTurn`), with `setInput(text)` and `setOutput(text)`, which set `input.value` and `output.value` (the question and the answer of the turn, plain text) on the span. A non-string throws `TypeError`. A function without parameter still works.

### Changed

- `conversation()` trims the `title` option (it is free text) instead of throwing when it has surrounding white space. An empty title (after trimming) or one longer than 256 characters still throws `TypeError`. The ids and the other keys stay strict.

## [0.3.0] - 2026-12-04

Requires `@ctxflow/semconv` 0.3.0.

### Added

- `pipeline(id, [options], fn)` and `pipelineContext(id, options, base)`: the pipeline id, name and parent in the baggage for a block. `step(name, [options], fn)`: a span `step <name>` with artifacts in and out; `fn` may be async, and the span ends when its promise settles. `artifact(kind, id, { hash })`, `stepAttributes()` and `plainValueId()`, with the same output as the Python SDK (`step_attributes`, `plain_value_id`).
- `agentTurn(agent, fn)`: runs `fn` (sync or async) as one `invoke_agent <agent>` span, the same span as the PHP `agentTurn()`. `chunkId(sourceId, sourceVersion, chunkerVersion, ordinal)`: the deterministic chunk id (C2), same output as the Python `chunk_id` (vector `chunk-id.json`).

### Changed

- `IdentityProcessor` copies every key of `BAGGAGE_KEYS` (the identity keys and the pipeline keys).

### Fixed

- `dataWriteSpan` ended the span as soon as an async block returned its promise, so the span did not cover the work after the first `await` and a rejection did not mark it as an error. It now ends when the promise settles (the same behaviour as the new `step`).
- Mixed fleets: a service on an SDK older than 0.3 does not copy the `ctxflow.pipeline.*` baggage keys, so its spans lose the pipeline (no error). A receiver on an older semconv drops the `ctxflow.pipeline.*` and `ctxflow.step.*` keys: update the receiver before the SDKs.

## [0.2.5] - 2026-12-02

### Added

- Hash helpers `sourceHash`, `textHash`, `contentHash`, `normalizeText`, `chunkTextHashes` and `asId`, with the same output as the Python SDK (`source_hash`, `text_hash`, `content_hash`, `normalize_text`, `chunk_text_hashes`, `as_id`): `ctxflow.source_hash` of a document, the text hashes of `ingest.upsert`, and the text hash to match retrieval `item_hashes`. Plain sha256, no key; they use `node:crypto` only.

### Changed

- `declareDataRead` and `declareDataOperation` log one OpenTelemetry `diag.warn` (once per helper) when they write nothing because there is no active span or it is not recording (it ended or was sampled out). The output is the same as before.

## [0.2.4] - 2026-12-02

### Added

- `dataOperation(operation)` and `declareDataOperation(operation)`: declare what a tool or a call does to the client system (`read`, `write`, `update` or `delete`) as `ctxflow.data.operation`, with the same output as the Python `data_operation`. A value outside the four gives no attributes, never an error.

- `dataWrite(source, ids, versions)` and `dataWriteSpan(source, ids, versions, block)`: declare the records an app or an ETL wrote (ids and new versions; never the content) on one `data.write` span, with the same output as the Python `data_write`.

- `dataRead(kind, source, ids, versions, options)` and `declareDataRead(...)`: declare the records a tool returned (table or endpoint, ids, versions; never the content) as the `ctxflow.data.*` attributes, with the same output as the Python `data_read`. `dataRead` returns the attributes; `declareDataRead` writes them on the active span. Ids leave as the app declares them: pass a surrogate id if a key is personal data.

- `conversation(id, { title }, fn)`: optional readable title, set as `ctxflow.conversation.title` on every span started inside. It lives in a process-local context key and is never put in the baggage. A nested call with the same id inherits it, one with another id starts without it, and an inner `title` wins.

### Changed

- Depends on `@ctxflow/semconv` 0.2.4.

## [0.2.3] - 2026-11-30

### Changed

- npm package page: `author` and more keywords. The README links the SDK specification on GitHub (the relative link did not work on npm).

## [0.2.2] - 2026-11-29

### Added

- First npm release of `@ctxflow/otel`.

### Removed

- `CTXFLOW_USAGE`, `CTXFLOW_USAGE_THRESHOLD` and `CTXFLOW_USAGE_RETRIEVAL_TOOLS` are no longer read (the context usage judgement was removed from ctxflow): a bad value is not an error any more, and `Config` has only `deterministicIds`.

## [0.2.1] - 2026-11-29

### Added

- First version of the JavaScript and TypeScript SDK (Node.js 22.15+, `@opentelemetry/api` 1.10 as a peer dependency), a thin OpenTelemetry distribution on `@opentelemetry/sdk-node`: `Config.fromEnv` (the `CTXFLOW_*` variables, with the Python `float()` grammar and Unicode trim), `conversation()` (conversation, user, session and turn in the baggage; `AsyncLocalStorage`), the identity span processor (baggage to span attributes), `init()` and the zero-code entry `node --import @ctxflow/otel/register`.
- The resource carries `telemetry.distro.name` (`@ctxflow/otel`), `telemetry.distro.version` and `ctxflow.semconv.version` (the `SEMCONV_VERSION` of the contract). No host, process or OS detectors.
- `init()` throws `ProviderConflictError` when another tracer provider is registered; the zero-code entry never stops the app (any error of `init()`, also an invalid `CTXFLOW_*` value, is one warning and the app runs without ctxflow), and does nothing with `OTEL_SDK_DISABLED=true`. `shutdown()` is exported; the entry flushes on `beforeExit`, `SIGTERM` and `SIGINT`. Export warnings are shown by default. `OTEL_BSP_*` and `OTEL_TRACES_EXPORTER=none|console` are honoured; no metrics or logs exporter starts.
- OTLP/HTTP protobuf export, batched. Topologies A (collector) and B (core directly) as in `docs/sdk-spec.md`.
- No usage scoring, no text hashing and no custody: the core computes usage from the text it receives.
- A `ctxflow.turn` above 2^53 - 1 is not copied to a span (an OpenTelemetry JS attribute cannot hold an int64); it is dropped with the warning of an invalid turn. `conversation()` still accepts a `bigint` or digit string up to 2^63 - 1 for the baggage.
