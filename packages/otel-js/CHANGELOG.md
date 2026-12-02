# Changelog

All notable changes to `@ctxflow/otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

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
