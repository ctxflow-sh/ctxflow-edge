# ctxflow-otel

ctxflow OpenTelemetry distribution for Python: identity from baggage, usage analytics and an optional content custody on top of the OpenTelemetry SDK. By default (ADR-014) the text leaves: prompts, answers, chunk text, tool results and exceptions reach ctxflow. Install the instrumentations you need (OpenInference, Traceloop...) yourself.

## Quickstart

Requires Python 3.12 or later.

```sh
pip install ctxflow-otel         # or ctxflow-otel[mcp] to propagate identity through MCP
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # a ctxflow collector, or ctxflow-core's OTLP endpoint
# Default: text leaves (CTXFLOW_CUSTODY=off), no key needed. For custody (content never leaves):
# export CTXFLOW_CUSTODY=on CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"
```

| `CTXFLOW_CUSTODY` | Text | Chunk ids | Text hashes, `source_hash` | Usage span | `CTXFLOW_HMAC_KEY` |
|---|---|---|---|---|---|
| `off` (default) | leaves | as stored | sha256 (keyed `k:<key id>:<hex>` with a key) | yes, without a key | optional |
| `on` | removed in the SDK | `k:<key id>:<hex>` | `k:<key id>:<hex>` | only with a key | required: without it no chunk ids, hashes or usage span leave (the SDK warns once at startup) |
| `collector` | removed in your collector (custody config) | HMAC (SDK with a key, else the collector; ingestion without a key in the SDK emits no `ctxflow.chunks.ids`) | HMAC with a key (else recomputed or removed by the collector) | scored by the collector | required in the collector; in the app it keys ids and hashes at ingestion (the SDK warns once at startup without it) |

Each exported span declares the mode on its resource: `ctxflow.custody.mode` (`off`, `on` or `collector`; `on` when `collector` was asked but the exporter sends to ctxflow itself) and, when `CTXFLOW_HMAC_KEY` is set (any mode), `ctxflow.custody.key_id`: the 8-hex id of the key (not secret), so the core shows that a key is configured and detects different keys in ingestion and agent.

Check a host's setup (config, custody key and its id, exporter endpoint and API key; with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`, the core as the collector reaches it):

```sh
ctxflow-otel check          # or: python -m ctxflow_otel check; exit code 1 if a check failed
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

Hashes in the ingestion sections below: a "keyed hash" is the HMAC under `CTXFLOW_HMAC_KEY`. Without a key it is the plain sha256 with `CTXFLOW_CUSTODY=off`, and there is none with custody (the "without a key" cases below apply to custody only).

## Ingestion (LlamaIndex)

`pip install "ctxflow-otel[llamaindex]"` (llama-index-core 0.14.x). Chunks get the ctxflow source identity and `ingest.*` spans, with no manual spans.

- **Level 0 (no code):** `init()` or `ctxflow-instrument` registers one dispatcher span handler when `llama_index.core` is imported (apps that never ingest never load it). It stamps every `NodeParser` output in `IngestionPipeline.run`, `run_transformations`, `VectorStoreIndex.from_documents` (with or without `transformations=`), `index.insert`, chained and hierarchical parsers, custom `NodeParser` subclasses and parsers built before `init()`. `pipeline.transformations` is never changed.
- **Level 1 (one line):** `from ctxflow_otel.ingest.llamaindex import ctxflow_transformations`, then `IngestionPipeline(transformations=ctxflow_transformations([...]))`. It adds a picklable stage after each parser, so it also covers `arun` and `num_workers > 1`. Its settings are part of the pipeline cache key. If both levels are on, nothing is stamped twice.

Each chunk carries `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version` and `id_mode` in its metadata, hidden from embedding models and LLMs (`excluded_*_metadata_keys` of the chunk; your Documents are not changed). Spans: `ingest.run`, `ingest.parse` (`load_documents`), `ingest.chunk`, `ingest.embed`, `ingest.upsert`; they hold ids, hashes and lengths, never text.

- `source_id`: `ctxflow.source_id` metadata, else `file_path` relative to `CTXFLOW_SOURCE_ROOT`, else the document id (warning if it is random and ids are deterministic). Never an absolute path. `load_documents(root)` sets it (and `source_hash`, the HMAC of the file with `CTXFLOW_HMAC_KEY`, only with a key) for you.
- `source_version`: `ctxflow.source_version` metadata, else `with source_version("v2"):`, else `CTXFLOW_SOURCE_VERSION`, else the label `k:<key id>:<12 hex>` of the keyed content hash (`h:<12 hex>` of a plain one with `off`) with a one-time warning, or the constant `unversioned` without a key (`CTXFLOW_HMAC_KEY`). That fallback is not a corpus version label. Set the version explicitly.
- `CTXFLOW_DETERMINISTIC_IDS=on`: chunk ids are `uuid5(source_id | source_version | chunker_version | ordinal)`. With a stable document id (`load_documents`, or your own `id_`) the ordinal is `<doc_id>:<i>`, the chunk position inside that document, so inserting page by page, `num_workers > 1` and re-ingesting after one page changed never collide. With a random document id the ordinal is `h:<16 hex>` of the keyed hash of the document text plus the page occurrence and position, or `o:<occurrence>:<position>` without a key (content-free: the order decides). A plain digest of the text is never used. Chained parsers join their chunker versions with `/`; the chunker version also holds the parameters that change the chunks (chunk size and overlap, `chunk_sizes`, window and buffer sizes, breakpoint threshold, embedding model name). Every relationship is rewritten, so none dangles.

Limits:
- Level 0 does not cover `arun` (the run and embed spans appear, but no C1 and no ids), `num_workers > 1`, or `parser.get_nodes_from_documents(docs)` called directly (call `parser(docs)` instead). Use level 1 for `arun` and workers.
- Any `IngestionCache`, including the default in-memory one of each pipeline, keeps the chunks and the version of its first run at level 0. Use level 1 if the version changes while a cache lives.
- If both levels are on, the first one to stamp sets the id mode (a stage never turns deterministic ids back into default ones; it does upgrade default chunks to deterministic). A stage with an explicit version re-stamps chunks of another version, such as a cached output.
- `ingest.embed` is emitted only inside a run, a pipeline embed stage or an index insert/build.
- `ingest.parse` is a root span: `load_documents` runs before the pipeline. No `ingest.delete` span (LlamaIndex has no hook).
- Only llama-index-core 0.14.x is tested.

## Ingestion (Unstructured)

`pip install "ctxflow-otel[unstructured]"` (unstructured 0.27.x with `md`, unstructured-ingest 1.12.x). `init()` or `ctxflow-instrument` wraps the library when it is imported (`init()` imports nothing itself). Call `init()` before `from unstructured... import partition` or the old function stays, and before you create a `Pipeline`: `Pipeline.__init__` calls `set_tracer_provider`, so a Pipeline built first sends its spans to the library's provider, without custody. The library's own step spans (`partition`, `chunk`, `upload`...) reach your exporter too. Tested with md, txt and html.

- `partition` / `partition_*` -> `ingest.parse` (keyed hash of the original file, source id, version, text length). `chunk_by_title`, `chunk_elements` and `partition(chunking_strategy=...)` -> `ingest.chunk`, one span per chunk call and source.
- `unstructured-ingest`: `Pipeline.run` -> `ingest.run`; chunk step -> `ingest.chunk`; embed step -> `ingest.embed` (with `ctxflow.embed_model`); destination write -> `ingest.upsert` (sync, async and batch uploaders). The source id is the connector's `rel_path` (extension kept).
- C1 is in each chunk's `ElementMetadata` as the ad-hoc keys `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version`, `id_mode`. They survive `elements_to_json`, `elements_from_dicts` and the pipeline's ndjson/json files. A stager that flattens elements into rows (SQL, vector stores) keeps them as top-level `ctxflow.*` fields when the destination accepts extra fields; a destination with a fixed table schema drops those it has no column for.
- `source_id`: from the parse step, else `file_directory/filename` relative to `CTXFLOW_SOURCE_ROOT`, else the bare file name (set `CTXFLOW_SOURCE_ROOT`). `source_version`: `with source_version("v2"):` / `CTXFLOW_SOURCE_VERSION`, else the connector's `data_source.version`, else `h:<12 hex>` of the keyed file hash, or `unversioned` without a key (warning once).
- Ids: with `CTXFLOW_DETERMINISTIC_IDS=on`, `chunk_id = uuid5(source_id | source_version | chunker_version | <base>:<i>)`. `i` is the position among the chunks of one chunk call and source. `base` is `h:<16 hex>` of the keyed hash of the first input element id when it is content-derived (partition ids hash filename, text, page and position), else `h:<16 hex>` of the keyed hash of the input texts. Without a key `base` is `o:<elements>:<first page>`, never the library's content-derived id (stable only with a stable source id). With a key, a source chunked in several calls gets distinct ids; without one, calls with as many elements and the same first page share ids. The same inputs give the same ids. The ids are applied again after the library's own re-hash. Off: the library's ids stay and `id_mode=default` is recorded.
  - Why: `chunk_by_title` returns random ids, and the library's re-hash uses only the bare file name, text and position, so `a/x.md` and `b/x.md` with the same text collide.
  - In the pipeline, the destination's primary key is the library's own (a uuid5 of the element id), not the C2 id. The C2 id lives in `element_id` (and in the spans). Join on `element_id`.
  - Chunker version: `unstructured-<by_title|basic>-<10 hex>` of the effective options (library defaults resolved), the same for the direct call and the pipeline.

Limits:
- A chunk call over several documents is split per source (each chunked alone), so its output differs from the library's even with ids off.
- Run the pipeline with `num_processes=1`: with more, the steps run in forked workers and their spans are lost.
- Chunk strategies the pipeline does not run locally (`by_page`, `by_similarity`, API chunking) get no C1 and keep the library's ids; `ingest.upsert` then has no `id_mode`.
- Not covered: the Unstructured API (`partition_by_api`, `chunk_by_api`) and `ingest.delete` (the pipeline does not propagate deletions).
- ctxflow does not change the library's own usage telemetry: set `DO_NOT_TRACK` / `SCARF_NO_ANALYTICS` yourself.
- Elements built by hand have no filename: source id is the label `k:<key id>:<12 hex>` of the keyed hash of their text (`h:<12 hex>` with `off` and no key), or a random `u:<12 hex>` per document without a key (not stable across runs: give a filename or set `CTXFLOW_HMAC_KEY`).

## Ingestion (Docling)

`pip install "ctxflow-otel[docling]"` (docling 2.150+, tested on 2.151.1). `init()` or `ctxflow-instrument` wraps, when Docling is imported, the public `DocumentConverter.convert_all` (`convert` calls it) and, if `llama-index-readers-docling` is installed, `DoclingReader.lazy_load_data`.

- Each converted file gets an `ingest.parse` span: `ctxflow.source_id` (path relative to `CTXFLOW_SOURCE_ROOT`, extension kept; outside the root the label `k:<key id>:<12 hex>` of the keyed file hash with a one-time warning, or the bare file name without `CTXFLOW_HMAC_KEY`), `ctxflow.source_hash` (HMAC of the ORIGINAL file bytes, with a key, not of the converted text) and `ctxflow.parse.chars` (length of the Markdown export; size only). A failed conversion marks the span as an error.
- With `DoclingReader` (markdown or JSON export) each Document gets `ctxflow.source_id` and `ctxflow.source_hash` in its metadata (hidden from embeddings and LLMs; your `extra_info` wins) and, if its id is random and the source id is a root-relative path, that path as its id. The LlamaIndex extra then stamps the chunks of `DoclingNodeParser` with the hash of the original file and, with `CTXFLOW_DETERMINISTIC_IDS=on`, stable ids. The chunker version is `llamaindex-docling-<chunker kind>-<hash>` (hash of `max_tokens`, tokenizer model, `merge_peers`... of the Docling chunker), joined with `/` to other parsers in a chain.

Limits:
- Without LlamaIndex nothing stamps the chunks of `HybridChunker` or other Docling chunkers: only `ingest.parse` is emitted. `ctxflow_otel.ingest.docling.source_metadata(path)` returns the C1 keys for your own chunks.
- Sources that are URLs get the span without `source_id`/`source_hash`. `convert_string` and the pairing of results with sources inside ZIP archives are not covered.
- `ctxflow.parse.chars` counts the characters of the text items (not tables cells or the exact export length). ZIP archive members, and every result after the first one that does not match its source, get no identity.
- Local verification: Docling is in the uv group `docling` (`uv sync --all-packages --group docling`); the default `uv sync` and CI do not install it (it pulls torch).

## Custody guarantee

Only with `CTXFLOW_CUSTODY=on` (`CTXFLOW_CUSTODY=collector` leaves the content to your ctxflow collector with the custody config, see the quickstart): prompts, completions, messages, document text and tool arguments and results never leave the process towards ctxflow: the value is removed and only its length in bytes (plus an HMAC-SHA256 if `CTXFLOW_HMAC_KEY` is set) is sent. User JSON such as `metadata` keeps only allowed keys. A span that cannot be redacted is dropped (fail closed). This holds at all three levels. Other exporters of the same provider are not changed: set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`). With the default (`off`) the content leaves as the app wrote it.

Apache-2.0. Documentation: https://docs.ctxflow.sh. Release notes: `CHANGELOG.md` in the source distribution.

Chunk ids: with custody (`on`), every chunk id the SDK exports (`ctxflow.chunks.ids`, `ctxflow.retrieval.item_ids`, `ctxflow.usage.*chunk_ids`, `retrieval.documents.N.document.id`) is the HMAC-SHA256 of the id under `CTXFLOW_HMAC_KEY`; without a key none is exported and no usage span is emitted. With `off` the ids leave as the store holds them, with or without a key.
