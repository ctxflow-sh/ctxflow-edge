# ctxflow-otel

ctxflow OpenTelemetry distribution for Python: identity from baggage and content custody (content never leaves the process) on top of the OpenTelemetry SDK. Install the instrumentations you need (OpenInference, Traceloop...) yourself.

## Quickstart

```sh
pip install ctxflow-otel         # or ctxflow-otel[mcp] to propagate identity through MCP
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # a ctxflow collector, or ctxflow-core's OTLP endpoint
export CTXFLOW_HMAC_KEY=...      # optional: keeps a keyed hash of each content value instead of only its length
```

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

Identity: `with ctxflow_otel.conversation("conv-42", user_id="u1", turn=3): ...` puts it on every span started inside.

## Ingestion (LlamaIndex)

`pip install "ctxflow-otel[llamaindex]"` (llama-index-core 0.14.x). Chunks get the ctxflow source identity and `ingest.*` spans, with no manual spans.

- **Level 0 (no code):** `init()` or `ctxflow-instrument` registers one dispatcher span handler when `llama_index.core` is imported (apps that never ingest never load it). It stamps every `NodeParser` output in `IngestionPipeline.run`, `run_transformations`, `VectorStoreIndex.from_documents` (with or without `transformations=`), `index.insert`, chained and hierarchical parsers, custom `NodeParser` subclasses and parsers built before `init()`. `pipeline.transformations` is never changed.
- **Level 1 (one line):** `from ctxflow_otel.ingest.llamaindex import ctxflow_transformations`, then `IngestionPipeline(transformations=ctxflow_transformations([...]))`. It adds a picklable stage after each parser, so it also covers `arun` and `num_workers > 1`. Its settings are part of the pipeline cache key. If both levels are on, nothing is stamped twice.

Each chunk carries `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version` and `id_mode` in its metadata, hidden from embedding models and LLMs (`excluded_*_metadata_keys` of the chunk; your Documents are not changed). Spans: `ingest.run`, `ingest.parse` (`load_documents`), `ingest.chunk`, `ingest.embed`, `ingest.upsert`; they hold ids, hashes and lengths, never text.

- `source_id`: `ctxflow.source_id` metadata, else `file_path` relative to `CTXFLOW_SOURCE_ROOT`, else the document id. Never an absolute path. `load_documents(root)` sets it (and `source_hash`, sha256 of the file) for you.
- `source_version`: `ctxflow.source_version` metadata, else `with source_version("v2"):`, else `CTXFLOW_SOURCE_VERSION`, else `h:<12 hex>` of the content hash with a one-time warning. Set it explicitly for ids that survive edits.
- `CTXFLOW_DETERMINISTIC_IDS=on`: chunk ids are `uuid5(source_id | source_version | chunker_version | ordinal)`, the ordinal counting per source across the whole parser call (all pages of a PDF together). Chained parsers join their chunker versions with `/`. Every relationship is rewritten, so none dangles.

Limits: level 0 does not cover `arun` (the run and embed spans still appear, but no C1 and no ids) or `num_workers > 1`; use level 1. A persisted `IngestionCache` does not see the source version at level 0 (use level 1). `ingest.parse` is a root span: `load_documents` runs before the pipeline. No `ingest.delete` span (LlamaIndex has no hook). Other versions of llama-index-core are not tested.

## Custody guarantee

With custody on (default, `CTXFLOW_CUSTODY=on`), prompts, completions, messages, document text and tool arguments and results never leave the process towards ctxflow: the value is removed and only its length in bytes (plus an HMAC-SHA256 if `CTXFLOW_HMAC_KEY` is set) is sent. User JSON such as `metadata` keeps only allowed keys. A span that cannot be redacted is dropped (fail closed). This holds at all three levels. Other exporters of the same provider are not changed: set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`).

Apache-2.0. Source: https://github.com/OscarRoLlo/ctxflow-edge
