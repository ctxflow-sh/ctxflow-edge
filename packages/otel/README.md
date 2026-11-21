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

- `source_id`: `ctxflow.source_id` metadata, else `file_path` relative to `CTXFLOW_SOURCE_ROOT`, else the document id (warning if it is random and ids are deterministic). Never an absolute path. `load_documents(root)` sets it (and `source_hash`, sha256 of the file) for you.
- `source_version`: `ctxflow.source_version` metadata, else `with source_version("v2"):`, else `CTXFLOW_SOURCE_VERSION`, else `h:<12 hex>` of the content hash with a one-time warning. That fallback is content-derived, not a corpus version label, and can differ between level 0 (hash of the document text) and level 1 (hash of the chunk texts). Set the version explicitly.
- `CTXFLOW_DETERMINISTIC_IDS=on`: chunk ids are `uuid5(source_id | source_version | chunker_version | ordinal)`. With a stable document id (`load_documents`, or your own `id_`) the ordinal is `<doc_id>:<i>`, the chunk position inside that document, so inserting page by page, `num_workers > 1` and re-ingesting after one page changed never collide. With a random document id it is the position among the chunks of the same `source_id` in one parser call (and a warning appears if the same source is chunked in several calls). Chained parsers join their chunker versions with `/`; the chunker version also holds the parameters that change the chunks (chunk size and overlap, `chunk_sizes`, window and buffer sizes, breakpoint threshold, embedding model name). Every relationship is rewritten, so none dangles.

Limits:
- Level 0 does not cover `arun` (the run and embed spans appear, but no C1 and no ids), `num_workers > 1`, or `parser.get_nodes_from_documents(docs)` called directly (call `parser(docs)` instead). Use level 1 for `arun` and workers.
- Any `IngestionCache`, including the default in-memory one of each pipeline, keeps the chunks and the version of its first run at level 0. Use level 1 if the version changes while a cache lives.
- If both levels are on, the first one to stamp sets the id mode (a stage never turns deterministic ids back into default ones; it does upgrade default chunks to deterministic). A stage with an explicit version re-stamps chunks of another version, such as a cached output.
- `ingest.embed` is emitted only inside a run, a pipeline embed stage or an index insert/build.
- `ingest.parse` is a root span: `load_documents` runs before the pipeline. No `ingest.delete` span (LlamaIndex has no hook).
- Only llama-index-core 0.14.x is tested.

## Custody guarantee

With custody on (default, `CTXFLOW_CUSTODY=on`), prompts, completions, messages, document text and tool arguments and results never leave the process towards ctxflow: the value is removed and only its length in bytes (plus an HMAC-SHA256 if `CTXFLOW_HMAC_KEY` is set) is sent. User JSON such as `metadata` keeps only allowed keys. A span that cannot be redacted is dropped (fail closed). This holds at all three levels. Other exporters of the same provider are not changed: set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`).

Apache-2.0. Source: https://github.com/OscarRoLlo/ctxflow-edge
