# Changelog

All notable changes to `ctxflow/otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

### Changed

- **Breaking:** the OpenAI (`openai-php/client`), Neuron AI and LLPhant instrumentations moved out of `ctxflow/otel` into their own packages: `ctxflow/otel-openai`, `ctxflow/otel-neuron` and `ctxflow/otel-llphant`. Class names and namespaces do not change. An app that uses one of them must also run `composer require ctxflow/otel-<library>`; without it the classes are not found.
- `ctxflow/otel` no longer lists `neuron-core/neuron-ai`, `openai-php/client` or `theodo-group/llphant` in `suggest` and `conflict`: each library package requires its library.

### Added

- `Ctxflow\Otel\GenAi`: the GenAI span helpers, traced HTTP client and stream, and provider dialects (OpenAI, Anthropic, Ollama) that the library packages share. Internal (`@internal`): not a public API.

## [0.8.1] - 2026-12-31

### Added

- **`sourceModifiedAt($value, $fn)`**: say when the document read inside `$fn` changed in its source system. Every `ingest.parse` span that starts inside gets `ctxflow.source_modified_at`. It returns the result of `$fn`.
- **`sourceModifiedAtAttributes($value)`**: the same value as attributes, to pass when you start the span yourself.
- The value is a `DateTimeInterface` or an RFC 3339 string with offset (`Z` included). Any other value sends nothing and logs one warning; the ingestion goes on. The rules are the same as in the Python SDK.

## [0.8.0] - 2026-12-29

Requires `ctxflow/semconv` ^0.8.0.

### Added

- **`prompt()`**: run a block with the live version of a prompt managed in ctxflow. A copy is fresh for 60 seconds. With several live versions, one conversation keeps one version. Without a copy the block takes `fallback`, or gets an error. The spans that start in the block carry `ctxflow.prompt.name` and `ctxflow.prompt.version`. The server must support prompt download.
- **`selection` helper**: wraps a reranker, a filter or any code between a search and the model, and records which items came in and which went out in one `retrieval.select` span. It writes ids, scores, text hashes and source keys, never the text of an item.

### Changed

- Text and attribute values are sent whole; the server sets the limits. There are no length checks on conversation, end-user, name, title and baggage values, and step lists are not cut at 2,000 items. The error body of an OpenAI call is not cut.
- When the SDK builds the tracer provider, it sets no limit on the number of span attributes. `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` and `OTEL_ATTRIBUTE_COUNT_LIMIT` still win.

## [0.7.0] - 2026-12-21

Version aligned with the 0.7.0 release; no changes.

## [0.6.0] - 2026-12-15

Requires `ctxflow/semconv` ^0.6.0. No breaking changes.

### Added

- `Ctxflow\Otel\tool($block, $name, $callId = null)`: opens an `execute_tool <name>` span with the `ctxflow.tool.*` attributes around `$block`. A failure is recorded on the span and thrown again.
- `conversation(..., turn: 'agent')`: opens the `invoke_agent <agent>` turn span.
- `step($block, $name, $inputs, $attempt, $propagate)` and `Pipeline::step()`: open the same span as `pipeline(..., step: $name)` inside a pipeline. Outside a pipeline they open the span with no pipeline keys and log a warning.
- openai-php: the Azure provider; a refusal is recorded as text.
- LLPhant: chats of OpenAI-compatible providers (Mistral, Gemini), Anthropic and Ollama, embeddings, `cache_write` tokens and Ollama timeouts.

### Changed

- `conversation()` and `pipeline()` without a step also mark the span that is active when they are called. The first mark wins. A block that marks no span logs one warning per helper and per process.

### Fixed

- openai-php: a streamed response ends its span at the end of the stream, also for Responses API events and errors.
- LLPhant: the OpenAI-compatible clients do not follow redirects; one span per call.
- Neuron AI: a failed tool is marked as an error only when its name is unique in the step.

## [0.5.0] - 2026-12-12

Requires `ctxflow/semconv` ^0.5.0. Breaking changes: `step()` and `Step` are removed, `conversation()` arguments change, and the SDK no longer writes the old attribute names. See the [migration note](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.5.0/docs/migration-span-wrappers.md).

### Added

- `pipeline($block, $pipelineId, $name, $parent, $step, $inputs, $attempt, $propagate)`: with `$step` it opens the span `step <step>` and gives `$block` a `Pipeline` with `output($value, $derivedFrom)`. It replaces `step()`. Inside a `pipeline()` block with the same id it reopens that pipeline and keeps its name and parent.
- `$propagate` argument of `conversation()` and `pipeline()` (default `false`): with `true` the keys also go in the baggage, which travels in plain HTTP headers to every service the process calls.
- `conversation($block, $conversationId, $endUserId, $title, $propagate)`: `$endUserId` is the end user of the conversation (`ctxflow.end_user.id`).
- `dataWriteSpan()` and `DataWrite::attributes()` write `ctxflow.data.operation` = `write`. Inside a `pipeline()` block `dataWriteSpan()` also carries the pipeline id, name and parent.
- An exception thrown in a `conversation()` block or in a `pipeline()` block without a step is recorded on the active span (exception event, ERROR status) and rethrown. The `exception` event carries `ctxflow.conversation.id`, or `ctxflow.pipeline.id` (and the name, if set). `ActiveSpan::recordError()` does it.

### Changed

- `conversation()` and `pipeline()` open no span: they mark the spans started in the block with the conversation and pipeline keys. `agentTurn()` or a step starts a trace when no span is active, and is a child of the active span otherwise.
- The baggage is off by default (it was always on). The marks stay in the process-local context and reach the backend with the spans; pass `propagate: true` for a service you call to see them. A block with `propagate: false` removes the baggage keys of its own kind for the duration of the block.
- A `conversation()` with the id of the enclosing conversation reopens it and keeps its title and end user; another id inherits nothing. The local mark replaces the baggage keys of the conversation as a whole.
- The identity processor never overwrites a key the span already has at start.
- The SDK writes only `ctxflow.*` keys. `agentTurn()` writes `ctxflow.agent.operation` = `invoke` and `ctxflow.agent.name`, in place of `gen_ai.operation.name` = `invoke_agent` and `gen_ai.agent.name`. The span name stays `invoke_agent <agent>`. The instrumentations of libraries (LLPhant, Neuron AI, OpenAI) still write the GenAI convention for the spans of the library.

### Removed

- `step()` and `Step`. Upgrade: replace `step($block, $name, $inputs)` by `pipeline($block, $pipelineId, step: $name, inputs: $inputs)`; the id is required.
- `conversation()` arguments `$sessionId` and `$turn`; `$userId` is now `$endUserId`. The turn index has no key any more (it is the rank of the turn by start time in the conversation).
- The copy of the baggage keys `session.id`, `gen_ai.conversation.id`, `user.id` and `ctxflow.turn` to spans. Upgrade: read `ctxflow.conversation.id` and `ctxflow.end_user.id`, and drop any reader of `ctxflow.turn`, `gen_ai.operation.name` = `invoke_agent` and `gen_ai.agent.name` written by `agentTurn()`.
- Upgrade for the marks: code that relied on `conversation()` or `pipeline()` opening a span, or on the baggage reaching other services, must open its own span and pass `propagate: true`.

## [0.3.1] - 2026-12-05

### Added

- `agentTurn($block, $agent)`: `$block` receives an `AgentTurn`, with `setInput($text)` and `setOutput($text)`, which set `input.value` and `output.value` (the question and the answer of the turn, plain text) on the span. A block without parameter still works.

### Changed

- `conversation()` and `Conversation::start()` trim `$title` (it is free text) instead of throwing when it has surrounding white space. An empty title (after trimming) or one longer than 256 characters still throws `InvalidArgumentException`. The ids and the other keys stay strict.

## [0.3.0] - 2026-12-04

Requires `ctxflow/semconv` ^0.3.0.

### Added

- `pipeline($block, $pipelineId, $name, $parent)` and `Pipeline::start()`: the pipeline id, name and parent in the baggage for a block. `step($block, $name, $inputs, $attempt)` and `Step::start()`: a span `step <name>` with artifacts in and out, with `$s->output($value, $derivedFrom)` and `$s->end($error)` (idempotent). `artifact()`, `Bytes` (a PHP string does not say whether it is text or bytes; a string that is not valid UTF-8 is an error), `Step::attributes()` and `Step::plainValueId()`, with the same output as the Python SDK.
- `chunkId()` and `Hash::chunkId()`: the deterministic chunk id (C2), same output as the Python `chunk_id` (vector `chunk-id.json`).

### Changed

- `IdentityProcessor` copies every key of `Semconv::BAGGAGE_KEYS` (the identity keys and the pipeline keys).
- Mixed fleets: a service on an SDK older than 0.3 does not copy the `ctxflow.pipeline.*` baggage keys, so its spans lose the pipeline (no error). A receiver on an older semconv drops the `ctxflow.pipeline.*` and `ctxflow.step.*` keys: update the receiver before the SDKs.

## [0.2.5] - 2026-12-02

### Added

- Hash helpers `Hash::sourceHash()`, `textHash()`, `contentHash()`, `normalizeText()`, `chunkTextHashes()` and `asId()` (also the functions `sourceHash()`, `textHash()`, ...), with the same output as the Python SDK (`source_hash`, `text_hash`, `content_hash`, `normalize_text`, `chunk_text_hashes`, `as_id`): `ctxflow.source_hash` of a document, the text hashes of `ingest.upsert`, and the text hash to match retrieval `item_hashes`. Plain sha256, no key. NFC uses `ext-intl` when loaded (in `suggest`), else the new requirement `symfony/polyfill-intl-normalizer`.

### Changed

- `DataRead::declare` and `DataOperation::declare` (also `declareDataRead(...)` and `declareDataOperation(...)`) log one warning in the OpenTelemetry SDK log (once per helper) when they write nothing because there is no active span or it is not recording (it ended or was sampled out). The output is the same as before.

## [0.2.4] - 2026-12-02

### Added

- `DataOperation::attributes(...)` (also `dataOperation(...)`) and `DataOperation::declare(...)` (also `declareDataOperation(...)`): declare what a tool or a call does to the client system (`read`, `write`, `update` or `delete`) as `ctxflow.data.operation`, with the same output as the Python `data_operation`. A value outside the four gives no attributes, never an error.

- `DataWrite::attributes(...)` (also `dataWrite(...)`) and `DataWrite::span(...)` (also `dataWriteSpan(...)`): declare the records an app or an ETL wrote (ids and new versions; never the content) on one `data.write` span, with the same output as the Python `data_write`.

- `DataRead::attributes(...)` (also `dataRead(...)`) and `DataRead::declare(...)` (also `declareDataRead(...)`): declare the records a tool returned (table or endpoint, ids, versions; never the content) as the `ctxflow.data.*` attributes, with the same output as the Python `data_read`. `attributes` returns them; `declare` writes them on the current span. Ids leave as the app declares them: pass a surrogate id if a key is personal data.

- `conversation(..., title: '...')` and `Conversation::start(..., $title)`: optional readable title, set as `ctxflow.conversation.title` on every span started inside. It lives in a process-local context key and is never put in the baggage. A nested block with the same id inherits it, one with another id starts without it, and an inner `$title` wins.

### Changed

- Requires `ctxflow/semconv` 0.2.4 in the local path repositories.

## [0.2.3] - 2026-11-30

### Changed

- Packagist page: `authors`, `support` (issues, source and docs point to `ctxflow-sh/ctxflow-edge` and docs.ctxflow.sh, not the read-only mirror) and more keywords.

## [0.2.2] - 2026-11-29

### Changed

- Accepts Guzzle 8: `guzzlehttp/guzzle` is `^7.15.2 || ^8.0.1` (the floors skip the versions with security advisories). No code change was needed. `theodo-group/llphant` 1.10.x requires Guzzle 7, so the LLPhant instrumentation runs on Guzzle 7 only; `ctxflow/otel-prism` follows its Laravel version (Laravel 12 and 13 before 13.26: Guzzle 7; 13.26 and later: Guzzle 7 or 8).
- Under Guzzle 8 a transport timeout sets `error.type` to `GuzzleHttp\Exception\ConnectTimeoutException`, `GuzzleHttp\Exception\NetworkTimeoutException` or `GuzzleHttp\Exception\ResponseTimeoutException` (Guzzle 7: `GuzzleHttp\Exception\ConnectException`).

### Removed

- `CTXFLOW_USAGE`, `CTXFLOW_USAGE_THRESHOLD` and `CTXFLOW_USAGE_RETRIEVAL_TOOLS` are no longer read (the context usage judgement was removed from ctxflow): a bad value is not an error any more, and `Config` has only `deterministicIds`.

## [0.2.1] - 2026-11-29

### Added

- First version of the PHP SDK, to the SDK specification (`docs/sdk-spec.md`): `Config::fromEnv()` (the four `CTXFLOW_*` variables, Unicode trim and digits), `Ctxflow::init()`, `conversation()` and `Conversation::start()`, the identity span processor (baggage to span attributes), `telemetry.distro.*` in the resource (no resource detectors), OTLP/HTTP protobuf export in batches that is flushed when the process ends, and zero-code start with `OTEL_PHP_AUTOLOAD_ENABLED=true`. No usage scoring, no read-side item identity (the core computes them). `ctxflow/semconv` is the generated `Semconv` class.
- Instrumentation of `openai-php/client` (optional, `suggest` only): `OpenAiInstrumentation::factory()` and `httpClient()` give chat completions and Responses API calls a GenAI span (`gen_ai.*`: model, token usage, input and output messages, `error.type`). A PSR-18 decorator, no PHP extension. Streamed calls are not traced.
- Laravel Prism is instrumented by the sibling package `ctxflow/otel-prism` (`suggest` only): it needs `illuminate/support`, which this package must not require.
- `agentTurn($block, $agent)`: runs a block as one `invoke_agent <agent>` span (agent turn), recording and rethrowing exceptions. The openai-php error span uses the provider error code as `error.type`.
- Instrumentation of LLPhant (optional, `suggest` only): `LlphantInstrumentation::openAiConfig()` gives an `OpenAIConfig` whose client is an `openai-php/client` client with the traced HTTP client (each chat request is a GenAI span), and `LlphantInstrumentation::tool()` gives each tool call an `execute_tool` span. OpenAI chat only; streamed chats are not traced. Conflicts with `theodo-group/llphant` below 1.10.11.
- Instrumentation of Neuron AI 4.x (`neuron-core/neuron-ai`, optional, `suggest` only; conflicts below 4.0 and from 5.0): `NeuronInstrumentation::instrument($agent)` subscribes to the observability events of the agent and gives each run an `invoke_agent` span, each model call a GenAI `chat` span (model, token usage, input and output messages, `error.type`) and each tool call an `execute_tool` span. Works with every Neuron provider. `agentTurn()` is not needed around a run (and adds no second `invoke_agent` if used).
