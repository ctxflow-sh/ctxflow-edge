# Changelog

All notable changes to `ctxflow-otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Changed

- **Breaking: the text leaves by default (ADR-014).** `CTXFLOW_CUSTODY` takes `off` (new default), `on` or `collector`. With `off` prompts, answers, retrieved and written chunk text, tool results and exceptions are exported as they are; chunk ids leave as stored (`as_id`), with or without a key; text hashes (`item_hashes`, `chunks.text_hashes`) and `ctxflow.source_hash` are plain sha256 (same normalization), or the HMAC when `CTXFLOW_HMAC_KEY` is set, so they equal the custody values; no `ctxflow.custody.ids` marker (an incoming one is dropped); the usage span is emitted without a key, with ids as stored. Without a key and with `off` the `h:` ordinals, source ids and version labels derive from the plain `source_hash`. `on` and `collector` behave as before (ADR-006/013). **`off` no longer means `collector`**: set `collector` explicitly.
- Each exported span declares the mode it applied on its resource: `ctxflow.custody.mode` (`off`, `on` or `collector`; `on` when `collector` was asked but the exporter sends to ctxflow itself).
- **Breaking (API):** `Config.custody` is a `CustodyMode` (default `CustodyMode.OFF`) instead of a bool, plus `Config.hashing()`. New `ctxflow_otel.text.Hashing` (id and hash rule of a mode) and `plain_text_hash`. `item_identity`, `usage_attributes` and `emit_usage` take a `Hashing` instead of a key; `UsageProcessor` has a keyword `custody` (default `True`). `ctxflow_otel.ingest.common.hashing()` replaces `hmac_key()`. New `ctxflow_otel.export` (`RebuildingSpanExporter`, `TextSpanExporter` for `off` and `collector`, `SpanParts`, `rebuild_span`); `CustodySpanExporter` (for `on`) is built on it and `redact_span` takes an optional resource.
- The usage processor runs with `off` and `on` (not with `collector`).
- `ctxflow.custody.hashes=hmac` on every span the SDK exports with the key (any mode): its content hashes and `h:` labels are keyed. `ctxflow.custody.ids=hmac` is also set on spans whose own chunk ids (`ctxflow.chunks.ids`, `ctxflow.retrieval.item_ids`, usage ids) the SDK keyed: with `on`, and with `collector` and the key on spans with no store document id. Incoming markers are dropped. A custody collector uses them to avoid hashing twice.

## [0.2.1] - 2026-11-24

### Added

- Usage analytics in the SDK (ADR-013, signal S7): `UsageProcessor` scores each turn when its local root span ends (`lexical-overlap-v1`, 3-gram containment, threshold 0.2, same results as the edge worker) from the answer and the retrieved items' text, before the custody removes it, and emits a `ctxflow.usage` span with ids and scores. The text never leaves the process. Items come from retriever spans (OpenInference or OTel GenAI attributes; OpenLLMetry only for the model output) and from the result of a retrieval tool call (remote retrieval over MCP: the span has `ctxflow.retrieval.tool` or its name is in `CTXFLOW_USAGE_RETRIEVAL_TOOLS`, and the result is a JSON list of `{id, text}`; the result of any other tool is never read). The scoring runs on a worker thread, not on the app thread; a remote-parent tool root (an MCP tool server) is not a turn. `init()`, `attach()` and `ctxflow-instrument` install it unless `CTXFLOW_USAGE=off`, or `CTXFLOW_CUSTODY=collector` (the collector scores there). `CTXFLOW_USAGE_THRESHOLD` sets the threshold (above 0, up to 1). `Config` has `usage` and `usage_threshold`.
- The scoring, the span content extraction and the turn evaluation are public pure modules (`ctxflow_otel.usage.score`, `.extract`, `.evaluate`), pinned by the conformance vectors of `ctxflow-semconv`.
- Read-side item identity: a retrieval span gets `ctxflow.retrieval.item_ids`, `item_hashes` and `item_verifiable`, measured on the span (what the vector store returned, before reranker, compressor or snippet steps). The text hash is `ctxflow_otel.text.text_hash(text, key)`: HMAC-SHA256 under the customer key `CTXFLOW_HMAC_KEY` of the text after Unicode NFC, one space per whitespace run and trim. Without a key no hash is emitted (`item_hashes` and `chunks.text_hashes` are omitted; items stay verifiable by id). Ingestion and the agent must share the key. The index observer in the worker hashes the raw text, so it does not match (it goes away with the worker).
- **Chunk ids are pseudonymized (ADR-013).** A library id can derive from the text (Unstructured's default), so every exported chunk id is the HMAC-SHA256 hex of the id under `CTXFLOW_HMAC_KEY` (`ctxflow_otel.text.id_hash`), on the write and the read side: `ctxflow.chunks.ids`, `ctxflow.retrieval.item_ids`, `ctxflow.usage.chunk_ids` and `used_chunk_ids`, and the `retrieval.documents.N.document.id` attributes (also the reranker and input/output document variants), replaced in place by the custody. Without a key no chunk id is exported (the document id attributes are removed, `item_ids` and `item_hashes` are omitted, items are not verifiable) and the usage span is not emitted. `source_id` stays readable. Ingest and the agent must share the key.
- Id pseudonymization, follow-ups: the id keys come from the registry (`ctxflow_semconv.is_id_key`: OpenInference `*.document.id` and OpenLLMetry `db.query.result.id` / `db.search.result.id` events); a span whose ids the custody replaced carries `ctxflow.custody.ids=hmac`, which a later custody step (the collector) must honour instead of hashing again; one id rule on every path (`ctxflow_otel.text.as_id`: as stored, integers as digits, no trimming, booleans are no id); without a key `item_ids` is a list of empty strings (one per document) with `item_verifiable` false; chunk-id keys are not allowed inside `document.metadata`; a turn that retrieved nothing gets no usage span.
- Fixed: with another LlamaIndex span handler that makes spans current (OpenInference), our `ingest.run`, `ingest.embed` and `ingest.upsert` spans no longer stay the current span after ingestion (they are parented explicitly, never attached), so later agent turns do not become their children.
- `ctxflow.source_hash` is an HMAC-SHA256 with the customer key `CTXFLOW_HMAC_KEY` over the original document bytes (no normalization), in the ingestion extras (`ingest.parse`, `chunk`, `embed`, `upsert`, chunk metadata); without a key it is not emitted. New public helper `ctxflow_otel.source_hash(data)` for apps that set it by hand (`None` without a key). The unversioned version label is `h:<12 hex>` derived from the keyed hash, or `unversioned` without a key; parse and chunks always agree. **Breaking for C6:** the hash no longer equals the plain sha256 of the file that the worker's source observer publishes.
- Ids derived from content are never a plain digest: the source id of a document without a filename (Unstructured; Docling outside `CTXFLOW_SOURCE_ROOT`) and the `h:` ordinals of deterministic chunk ids for documents without stable ids come from the keyed hash with `CTXFLOW_HMAC_KEY` (stable across runs), and without a key are content-free: a random token per document (Unstructured; not stable across runs), the bare file name (Docling) or the chunk position (LlamaIndex; Unstructured: `o:<elements>:<page>` and the position, never the library's own content-derived element id).
- Write-side chunk identity (ADR-013): `ingest.chunk`, `ingest.embed` and `ingest.upsert` spans of the LlamaIndex and Unstructured extras carry `ctxflow.chunks.text_hashes` next to `ctxflow.chunks.ids`: `text_hash` of each chunk as stored, the same hash as the read side. Every document the pipeline reads (`ingest.parse`, also Docling) carries `source_id`, `source_version` and `source_hash` on each run, changed or not; without an explicit version (`source_version()`, `CTXFLOW_SOURCE_VERSION`) the version is the content-hash label `h:<12 hex>`.
- `CTXFLOW_CUSTODY=collector`: the SDK leaves content to your ctxflow collector (what `off` did; `off` still works). Invalid values now raise `ValueError` instead of meaning `on`. A warning is logged in that mode. Fail-closed (ADR-006): when the exporter carries a ctxflow key (`Bearer ctx_` in `OTEL_EXPORTER_OTLP_*HEADERS`) or points at `*.ctxflow.sh`, custody stays on and an error is logged (also with `attach()`); a public non-ctxflow host only warns. With `ctxflow-instrument` an invalid value is logged and the app starts without telemetry.

### Changed

- The usage processor resets its lock, queue, buffers and thread in a forked child (no hang, no repeated usage spans), and a span dropped by a full queue marks its trace as never scored.

- Dependency `ctxflow-semconv>=0.2,<0.3` (was `>=0.1,<0.2`), so it installs with `ctxflow-semconv` 0.2.0.

## [0.2.0] - 2026-11-22

Not published (no 0.2.0 upload; 0.2.1 is the first release on TestPyPI).

### Added

- Ingestion extras that emit `ingest.*` spans, C1 chunk metadata and deterministic chunk ids: `[llamaindex]`, `[docling]` and `[unstructured]`. Compatibility matrix in the README.
- `conversation()` helper and the `[mcp]` extra (MCP instrumentation from `init()`).
- Auto-instrumentation: OpenTelemetry distro, configurator and the `ctxflow-instrument` command; `attach()` for an existing provider.
- Custody in the SDK exporter: redaction of content, HMAC and length keys.

### Fixed

- Circular import between `init()` and the LlamaIndex extra.
