# ctxflow-edge

Everything of ctxflow that runs in the customer's environment: semantic conventions, the OpenTelemetry distribution, the collector, the edge worker and deployment. Licensed under Apache-2.0.

## Start here

Customer? Go to **[docs/quickstart.md](docs/quickstart.md)**. It covers everything you need, no checkout required: install the SDK, instrument retrieval, tools and answers (RAG example), run the collector and the edge worker (binary or Docker), the index and source observers (Docker compose example included), networking, `CTXFLOW_CUSTODY=collector` for usage analytics, and troubleshooting. The sections below are reference (collector, conventions, SDK, custody, worker settings); the last one, **Development**, is for contributors.

## Collector (reference)

The ctxflow OpenTelemetry Collector distribution (built from upstream components plus one own processor, `usage`; no fork; manifest `collector/builder-config.yaml`). How to run it: [docs/quickstart.md](docs/quickstart.md).

Gateway mode (`collector/config.gateway.yaml`): OTLP (gRPC `:4317`, HTTP `:4318`) → `memory_limiter` → `usage` → `custody_ids` → `transform/custody_pre` → `redaction/custody` → `transform/custody` → `batch` → OTLP/HTTP to ctxflow-core. Health check on `:13133`. The collector loads two files (`--config` twice, merged by confmap): the base config and `collector/generated/custody.yaml`, which defines `transform/custody_pre` and `transform/custody` (`redaction/custody` is in the base file). The Dockerfile `CMD` does the same.

### Usage processor (S7 for third-party instrumentation)

`collector/processors/usageprocessor` (Go, own module, built into the distribution by `builder-config.yaml`) scores, per trace, how much of the retrieved context the answer used, and emits the `ctxflow.usage` span: the collector side of ADR-013 for OpenInference, OTel GenAI and OpenLLMetry instrumentation without the ctxflow SDK. Same algorithm and threshold as the SDK (`lexical-overlap-v1`); the shared vectors in `packages/semconv/.../conformance/` (`usage-score.json`, `usage-turns.json`) are the tests: `make collector-test`. Cases marked `tool_results` are SDK-only (the collector sees the retrieval span of the tool server in the same trace).

- **Order:** `usage` is before the custody chain in the pipeline: it reads the text, forwards every batch unchanged and keeps only compact records (ids, answer and item text in memory, never exported). Its `ctxflow.usage` span goes through the custody chain after it. It never forwards text of its own. It computes no HMAC hash of items: those come from the SDK (read side).
- **Grouping:** per trace, whole-trace semantics. The root is the span without parent (or with a remote parent) that ended last, else the last `agent.turn`. A trace is scored `settle` (default 8 s) after its last span when it has a root, or after `idle_timeout` (30 s) without one (then marked incomplete). A trace that already has a `ctxflow.usage` span is skipped. If the text was already stripped upstream (custody markers, no text) the turn gets `ctxflow.usage.not_evaluated=no_text` instead of a score.
- **Chunk ids are pseudonyms.** The `custody_ids` processor (same Go module, `idprocessor`) replaces in place the id of each retrieved document (`retrieval.documents.N.document.id`, `reranker.input_documents.N...`, `reranker.output_documents.N...`, `input.documents.N...`, `output.documents.N...`; also in span events and links) by `HMAC-SHA256(CTXFLOW_HMAC_KEY, id)` as lowercase hex, exactly the SDK `id_hash` (vectors: `chunk-id.json`, section `pseudonym`), and removes it when there is no key. `ctxflow.usage.chunk_ids` and `used_chunk_ids` carry the same pseudonyms; without a key (`usage.hmac_key` empty) no usage span is emitted. The gateway config sets both keys from `CTXFLOW_HMAC_KEY`. The worker route copy keeps raw ids on purpose (worker, same network). **Any extra pipeline that exports to the core must list `custody_ids` (and the custody chain)**: a pipeline without it sends every raw id. It also covers `db.query.result.id` and `db.search.result.id` (OpenLLMetry) and a document id in a resource attribute. A span that carries the SDK marker `ctxflow.custody.ids="hmac"` is skipped (its ids are already pseudonyms; the value shape is never used to decide).
- **Limits** (`usage:` in `config.gateway.yaml`): `enabled`, `threshold`, `settle`, `idle_timeout`, `ttl` (300 s, a trace without a root is dropped), `max_traces` (1000), `max_bytes` (64 MiB), `max_trace_bytes` (8 MiB; past it the turn is incomplete). An evicted trace (count or bytes) is remembered (10,000 ids) and never scored; its later spans are ignored. The collector logs one warning when eviction starts.
- **With the worker route** `config.worker.yaml` sets `usage.enabled: false` (the worker scores until it is removed, ADR-013), so a trace is never scored twice.
- **Metrics and logs:** counters `ctxflow_usage_evaluated`, `_not_evaluated`, `_dropped_ttl`, `_evicted` and `_late_spans` go through the collector telemetry; a warning (at most one per 5 minutes) says when traces of third-party instrumentation arrive without text.

### Custody in the collector

The custody chain is `memory_limiter` → (`usage` → `custody_ids`) → `transform/custody_pre` → `redaction/custody` → `transform/custody` → `batch`. The order is in `collector/config.gateway.yaml`; the two transform processors are generated by `tools/custody_gen.py` (run by `make gen`, checked by `make gen-check`) from the dialect maps of the semconv registry. The derived-key prefixes are read from the registry (`custody.yaml`). The chain runs on span and span event attributes; resource and scope attributes only get the delete rules. There is no logs or metrics pipeline: **any pipeline added later must list the whole chain before `batch`**, and log bodies and log attributes are not covered yet.

- `drop` keys (prompts, completions, document text, `exception.message`...): `custody_pre` copies a string value to `ctxflow.custody.hmac.<key>` as `s:<value>` and writes its UTF-8 byte length to `ctxflow.custody.len.<key>`. `redaction/custody` replaces the value of the `ctxflow.custody.hmac.*` keys by the lowercase hex HMAC-SHA256 with `CTXFLOW_HMAC_KEY`. Then `transform/custody` deletes the original keys. The result is the same as the Python SDK custody: same HMAC input (`s:` tag plus UTF-8 bytes), same key names, same length. A value that is already 64 hex chars is left alone, so an HMAC from the SDK is not hashed twice.
- The span status description is removed and its length goes to `ctxflow.custody.len.status.description`.
- `filter` keys (JSON metadata): the JSON object is parsed and only the allow-listed keys (`FILTER_ALLOWED_KEYS`) are kept, then it is serialized again. An allowed key survives only with a scalar value or a list of scalars. If the object has nested values under allowed keys, only its scalar keys survive (a list is also lost in that object). If the value is not a JSON object (plain text, array, invalid JSON, not a string), the key is deleted (fail closed). Sub-keys of a filter key (`metadata.foo`) are deleted. A key that is both `drop` and `filter` is dropped.
- Only `ParseJSON` runs with `error_mode: ignore`. The parsed copies go to scratch attributes; the filter and the write-back run with `propagate` and copy the filtered result back, or delete the key. A statement error never leaves unfiltered JSON.
- A map or list attribute (kvlist) at a prefix of a content pattern (for example `gen_ai` = `{prompt: ...}`) is deleted whole, with no HMAC or length. `flatten` is not used for this: it would also split every list attribute into indexed keys.
- **Trust boundary of the id marker.** `custody_ids` skips the spans that carry `ctxflow.custody.ids="hmac"` (the SDK already pseudonymized their ids) and drops, on those spans, every id value that is not exactly 64 lowercase hex characters. A forged marker therefore cannot export a non-hex raw id, but a forged raw id that is itself 64 lowercase hex (a raw sha256) on a marked span still passes: like a forged `ctxflow.custody.len`, it cannot be checked. Only trusted emitters (your own apps) should reach the collector.
- A client-sent `ctxflow.custody.len.<key>` that is not an int is deleted for every key that the collector expands (see the index limit below); a forged length under any other key cannot be checked.

Limitations (differences vs the SDK custody):
- Only string values get an HMAC. Other types (number, bytes, list, map) are deleted with no HMAC and no length (the SDK also hashes them with a `b:` or `j:` tag).
- `CTXFLOW_HMAC_KEY` must be at least 32 bytes; the collector does not start with an empty or short key. The redaction step must stay in the pipeline: without it the raw copy would stay in `ctxflow.custody.hmac.*` (core rejects values that are not 64 hex chars).
- OTTL cannot iterate over the keys of a map. A pattern with one `*` (a list index) is expanded to the indexes 0..31; keys with another index are deleted without HMAC, length or filtering. A pattern with several `*` is deleted without HMAC or length. The delete regexes cover every index, so nothing leaks, but the data of index 32 and later is lost.
- Span links are not covered: OTTL v1.4.0 has no span link context. Span and event names are not touched.
- The collector looks at keys, not at values. Content in a key that no dialect lists is not removed.

| Env var | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Base URL of ctxflow-core (OTLP/HTTP), e.g. `https://core.example.com`. `https://` is mandatory outside dev (`tls.insecure: false`) |
| `CTXFLOW_API_KEY` | Project key, sent as `Authorization: Bearer <key>` |
| `CTXFLOW_HMAC_KEY` | Custody HMAC key, at least 32 bytes. Use the same key as the SDK custody if you want equal HMACs. The collector does not start without it |
| `CTXFLOW_WORKER_ENDPOINT` | Only with the worker route. Worker URL, default `http://127.0.0.1:4319`; plain http, private network only |

Operational notes:
- All variables must be non-empty. `make collector-run` checks this; the distroless image has no shell, so there you must check it yourself before `docker run`.
- Run the gateway in a private network only: the OTLP receivers have no auth or TLS yet.
- Give the container a memory limit (`docker run --memory ...`): `memory_limiter` uses `limit_percentage`, which needs a limit to be meaningful.
- Collector version changes in three places together: every `gomod` line of `collector/builder-config.yaml`, `OCB_VERSION` in the `Makefile` and the `OCB_VERSION` ARG in `collector/Dockerfile`. The distribution version (`dist.version`, image tag) is separate and follows the release.

### Worker route (optional)

`collector/config.worker.yaml` adds a second traces pipeline from the same OTLP receiver, a **content copy for the local edge worker** (ADR-006): `memory_limiter` → `filter/worker_loop` → `batch/worker` → OTLP/HTTP to `CTXFLOW_WORKER_ENDPOINT` (default `http://127.0.0.1:4319`, the `ctxflow-edge-worker usage` receiver). Enable it with a third `--config` (`make collector-run WITH_WORKER=1`; the image holds it as `/etc/ctxflow/worker.yaml`); without it the collector has no worker route and the default deployment needs no worker. The pipeline to the core is unchanged and keeps the custody chain; the worker pipeline has **no custody processors on purpose**, so the text reaches the worker and never the core.

- **Plain http, no key.** The worker endpoint is meant for loopback or a private network (same host, same compose network). Nothing is authenticated and no API key or header is sent to the worker. Never point it at ctxflow-core or at a public host: it would receive the text. `make collector-run WITH_WORKER=1` rejects hosts that are not loopback, a private address or a dotless service name.
- **No loop.** The worker exports `ctxflow.usage` spans (ids and scores only) to the collector. `filter/worker_loop` drops spans named `ctxflow.usage` from the worker pipeline; the worker also ignores them. In the core pipeline they pass the custody chain unchanged (no content key to touch).
- **Worker down or slow.** The worker exporter has its own `sending_queue` (32 MiB, never blocking) and a retry window of 10 s, separate from the core exporter. When the queue is full or the retries end, the content copies are dropped (a collector log line says so); the worker then scores those turns as incomplete or not at all. The core pipeline never waits for the worker, but both share one `memory_limiter`, so the worker queue is capped in bytes to keep a slow worker from using the shared memory budget.
- Worker and collector deployment: see [docs/quickstart.md](docs/quickstart.md), which has the compose file inline (worker without published ports). The repository also holds it as `examples/compose/docker-compose.yml` (repository only).

## Semantic conventions

The registry in `packages/semconv/registry/` (YAML, format in its `README.md`) is the only place where attribute keys, span names and enums are written. `tools/semconv_gen.py` generates from it:

| Output | Used by |
|---|---|
| `packages/semconv/src/ctxflow_semconv/_generated.py` | Python: `from ctxflow_semconv import SOURCE_ID, IdMode` |
| `packages/semconv/src/ctxflow_semconv/schema/ctxflow-attributes.schema.json` | Validation of a span's `attributes` (`ctxflow_semconv.attributes_schema()`); unknown `ctxflow.*` keys are errors |
| `packages/semconv/generated/ts/semconv.ts` | `ctxflow-core`, copied at a fixed tag; also has the dialect maps |

The dialect maps (`registry/dialects/`) list the keys of OpenInference, OTel GenAI and OpenLLMetry that carry content, each with a pinned convention version. They are generated as `DIALECTS` (Python, TS and `content-keys.json`). `ctxflow_semconv.content_kind(key)` and `isContentKey`/`contentKind` in TS give the same answer from the same compiled patterns.

`make validate-spike` exports `otel_spans` of the 4 spike databases to JSONL in a temp dir (`tools/validate_spike.py --out DIR` to choose it; `SPIKE_DB_URL_BASE` or `--db-url-base` for the server, default `postgresql://ctxobs:ctxobs@localhost:55432`), translates the `ctxobs.` prefix to `ctxflow.`, and validates attributes against the JSON Schema and span names against the registry. It also counts content attributes (expected 0). It fails on any error or content attribute. `--known-defects` (used by the make target) lists the documented spike defects separately; today only `ctxflow.turn` as a string.

Change the YAML, run `make gen` and commit the registry and the outputs together. Never edit the outputs by hand.

## ctxflow-otel (Python)

Adds identity (from baggage) and custody (content never leaves the process) to the OpenTelemetry SDK. Install the instrumentations you need (OpenInference, Traceloop...) yourself; ctxflow depends on none.

### Quickstart

The step-by-step guide with a copy-paste agent is [docs/quickstart.md](docs/quickstart.md). Summary:

```sh
pip install ctxflow-otel         # or ctxflow-otel[mcp] to propagate identity through MCP
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # a ctxflow collector, or ctxflow-core's OTLP endpoint
export CTXFLOW_HMAC_KEY=...      # optional: keeps a keyed hash of each content value instead of only its length
```

Pick one of three integration levels, from least to most control:

```sh
# 0 lines of code: opentelemetry-instrument with the ctxflow distro and configurator
OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 ctxflow-instrument python app.py
```

```python
# 1 line: same configurator, in process. Loads no instrumentation.
import ctxflow_otel

ctxflow_otel.init()  # idempotent; returns the TracerProvider
```

```python
# Processors only: you own the TracerProvider
ctxflow_otel.attach(provider)  # idempotent per provider
```

**Collector option.** Point the endpoint at the ctxflow collector (see [Collector](#collector-reference)) to get a second custody layer in your network. Keep `CTXFLOW_CUSTODY` on (default) unless you also run the edge worker route: usage analytics needs the text to reach the worker, so set `CTXFLOW_CUSTODY=collector` in the app, only when it exports to your own collector in a private network (see [docs/quickstart.md](docs/quickstart.md), section 4A).

**Custody guarantee.** With custody on (default), prompts, completions, messages, document text and tool arguments and results never leave the process towards ctxflow: only their length (and an HMAC if you set a key) is sent. This holds at all three levels. Details and limits: [Custody in `ctxflow-otel`](#custody-in-ctxflow-otel).

- `ctxflow-instrument` is `opentelemetry-instrument` with `OTEL_PYTHON_DISTRO=ctxflow` and `OTEL_PYTHON_CONFIGURATOR=ctxflow`. It loads every installed `opentelemetry_instrumentor`. `init()` loads none, except MCP and the ingestion extras when their extras are installed (see below): call the other instrumentors yourself. Setting either variable to another value disables the custody (a warning is logged). With bare `opentelemetry-instrument`, the first installed distro/configurator entry point wins, so select ctxflow explicitly.
- `init()` and `ctxflow-instrument` share one code path, `CtxflowConfigurator`, a subclass of the SDK's `_OTelSDKConfigurator` (private by name, but the extension point upstream documents for distros). It installs a `TracerProvider` (resource with `service.name` plus `telemetry.distro.name/version`), `IdentityProcessor`, and the exporter chosen by `OTEL_TRACES_EXPORTER` behind a `BatchSpanProcessor` over the custody. If `ctxflow-instrument` already configured the SDK, `init()` adopts that provider (no second export) and warns if the config you pass differs.
- Defaults, written to `os.environ` (user values win): `OTEL_TRACES_EXPORTER=otlp_proto_http`, `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`, `OTEL_METRICS_EXPORTER=none`, `OTEL_LOGS_EXPORTER=none`. Only traces get custody: a metrics or logs exporter set by you is not redacted (a warning is logged). `OTEL_SDK_DISABLED=true` makes the configurator do nothing.
- `OTEL_CONFIG_FILE` is not supported (declarative configuration ignores the ctxflow processors). `init()` raises. With `ctxflow-instrument` the error is logged and the app runs without telemetry (fail closed).
- `attach(provider)` adds `IdentityProcessor` and an OTLP/HTTP exporter (from `OTEL_EXPORTER_OTLP_*`, whatever `OTEL_TRACES_EXPORTER` says) behind the custody. If an SDK provider is already the global one, `init()` does the same with a warning; a non-SDK provider is an error. Propagators are left to `OTEL_PROPAGATORS` (default `tracecontext,baggage`).

Configuration comes from the standard `OTEL_*` variables (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, ...) and:

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_CUSTODY` | `on` | `on`, or `collector` to leave the content to your ctxflow collector (see below); other values raise `ValueError` |
| `CTXFLOW_HMAC_KEY` | unset | Secret used to hash content under custody |
| `CTXFLOW_DETERMINISTIC_IDS` | `off` | Deterministic chunk ids in the ingestion extras |
| `CTXFLOW_SOURCE_VERSION` | unset | Default source version of ingested documents |

`IdentityProcessor` copies these baggage entries to every span at start. The baggage key is the span attribute key:

| Baggage key / attribute | Type |
|---|---|
| `session.id`, `gen_ai.conversation.id`, `user.id` | string |
| `ctxflow.turn` | `int` in [0, 2^63-1] (anything else is skipped, one warning logged) |

String values longer than 256 characters are skipped with one warning. Trust boundary: identity comes from incoming baggage, so it is as trustworthy as the caller that sent it. Do not use it for authorization.

### Example and measured overhead

In the repository (not in the packages or images), `examples/agent-mcp/` has an agent and an MCP server at the 0-line and 2-line levels, `run_check.py` (identity and custody, 12 scenarios: SDK alone, collector, collector alone; stdio and HTTP) and `bench.py` (per-turn overhead). Per-turn overhead of `ctxflow_otel.init()` on a 5-span turn with a fake LLM (i7-12650H, Python 3.12, 600 turns per mode):

| metric | no OTel | ctxflow | delta |
|---|---|---|---|
| p50 | 1.950 ms | 2.193 ms | +0.243 ms (+12.5 %) |
| p95 | 2.726 ms | 3.773 ms | +1.046 ms (+38.4 %) |

Details, the check table and limits are in `examples/agent-mcp/RESULTS.md` (repository only).

### Identity and MCP

```python
from ctxflow_otel import conversation

with conversation("conv-42", user_id="u1", session_id="s1", turn=3):  # also `async with`
    ...  # every span started here carries the identity; MCP calls propagate it
```

`conversation()` validates its values (non-empty, trimmed, at most 256 characters, `turn` an int64 >= 0) and can be shared between concurrent tasks.

Install `ctxflow-otel[mcp]` to propagate trace context and baggage in MCP `params._meta` (stdio and streamable HTTP), through `openinference-instrumentation-mcp`. `ctxflow-instrument` and `init()` enable it (`ctxflow_otel.mcp.instrument_mcp()`); `attach()` does not, so call `instrument_mcp()` yourself if you own the provider. Needs `baggage` in `OTEL_PROPAGATORS` (the default; the configurator warns otherwise). The instrumentation creates no spans: the server needs its own (see `examples/agent-mcp/`).

- With `init()`, call the MCP client transports as module attributes (`from mcp.client import stdio; stdio.stdio_client(...)`) or call `init()` before importing them: the instrumentation replaces the function in its module, so `from mcp.client.stdio import stdio_client` done earlier keeps the uninstrumented one and the client sends no context. The same goes for servers: FastMCP binds `stdio_server` when it is imported, so with `init()` import `mcp.server.fastmcp` after calling it. `ctxflow-instrument` has no such limit (it instruments before the app starts).
- Baggage, `user.id` included, travels in `_meta` to every MCP server you call, third-party ones too. Do not put in `conversation()` what those servers must not see.
- Stdio servers get a minimal environment from the MCP SDK. `ctxflow_otel.mcp.child_env("my-server")` builds one that forwards `OTEL_*` and `CTXFLOW_*` (secrets included: only for trusted servers). The SDK closes the server's stdin, waits 2 s and then sends SIGTERM, so for stdio servers set `OTEL_EXPORTER_OTLP_TIMEOUT` below 2000 and a low `OTEL_BSP_SCHEDULE_DELAY` (`child_env` defaults to 1500 and 200) or the last spans are lost.

### Ingestion extras

`pip install ctxflow-otel[llamaindex]` adds the ingestion extra for LlamaIndex (`llama-index-core>=0.14,<0.15`; tested on 0.14.0 and 0.14.26). `init()` and `ctxflow-instrument` enable it (`ctxflow_otel.ingest.instrument_ingest()`; `attach()` does not, call it yourself). The shared helpers (C1 metadata, deterministic ids, `ingest.*` spans) are in `ctxflow_otel.ingest.common`.

- It uses the public instrumentation dispatcher of LlamaIndex (a span handler, no patching). The embedding spans (`ingest.embed`) find their scope by the names of LlamaIndex functions on the call stack (`embed_nodes`, `BaseEmbedding.__call__`), so they depend on those names: that is why the extra is pinned `<0.15`. Level 1 (`ctxflow_transformations`) is the explicit alternative for `arun` and `num_workers > 1`.
- Every node gets `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version` and `id_mode` (and `embed_model`) in its metadata, hidden from the embedding and LLM text. The source comes from the input documents: set `ctxflow.source_id`/`source_version`/`source_hash` in their metadata, or use `ctxflow_otel.ingest.llamaindex.load_documents(root, version)`, which hashes the original file. `source_hash` is an HMAC under `CTXFLOW_HMAC_KEY` (absent without a key). Without them: `file_path` or the document id, `source_version()` / `CTXFLOW_SOURCE_VERSION`, and the sha256 of the text.
- `CTXFLOW_DETERMINISTIC_IDS=on` gives each node `uuid5("ctxflow", source id | version | chunker version | ordinal)`, so re-ingesting the same version keeps the ids. The ordinal is `<document id>:<position>` for stable document ids and, for random (uuid4) ones, `h:<keyed hash of the text>:<k>:<position>` with a key or `o:<k>:<position>` without one (never a plain digest). The chunker version is `llamaindex-<kind>-<hash of the parser config>`, so any setting that moves chunk boundaries changes the ids. `source_id` and `load_documents` document ids keep the file extension (`a.md`, `a.txt`).
- Spans: `ingest.run`, `ingest.document`, `ingest.parse` (`load_documents`), `ingest.chunk`, `ingest.embed` and `ingest.upsert`, with ids, hashes and lengths only. `ingest.upsert` runs from the last transformation to the end of the run (vector store write and docstore update). `ingest.delete` is not emitted. A transformation served from the `IngestionPipeline` cache emits no span.

`pip install ctxflow-otel[docling]` (`docling>=2.150,<3`) adds `ingest.parse` for `DocumentConverter.convert`/`convert_all` with the keyed hash (HMAC under `CTXFLOW_HMAC_KEY`) of the original file, and gives `DoclingReader` documents (`llama-index-readers-docling`) the same C1 so the LlamaIndex extra stamps `DoclingNodeParser` chunks. See `packages/otel/README.md` for limits.

## Custody in `ctxflow-otel`

`init()`, `ctxflow-instrument` and `attach()` wrap the exporter in `CustodySpanExporter` (on by default; `CTXFLOW_CUSTODY=collector` disables it (`off` is the old name; ignored when the exporter carries a ctxflow key or points at `*.ctxflow.sh`) when a ctxflow collector in your network strips the content). Every span is rebuilt just before export, so no content attribute leaves the process:

| Attribute kind (from the dialect maps) | What is sent |
|---|---|
| `drop`: prompts, completions, messages, document text, tool arguments and results (span and event attributes) | The value is removed. `ctxflow.custody.len.<key>` holds its length in bytes (UTF-8; raw bytes for `bytes` values); with `CTXFLOW_HMAC_KEY` set, `ctxflow.custody.hmac.<key>` holds the hex HMAC-SHA256 of the value (a string as UTF-8, other values as sorted compact JSON; the input starts with a type tag `s:`, `j:` or `b:`, so a string and a list with the same text differ). An empty key counts as no key |
| `filter`: user JSON such as `metadata` or `document.metadata` | Only the keys allowed by `FILTER_ALLOWED_KEYS` / `FILTER_ALLOWED_KEY_PATTERNS` stay (C1 keys), and only with a scalar or a list of scalars as value. A value that is not a JSON object is treated as `drop` |
| Exceptions: `exception.message`, `exception.stacktrace` (dialect `otel-core`, in events) | Same as `drop` |
| Span status description | Removed (the status code stays); `ctxflow.custody.len.status.description` holds its length in bytes |
| Anything else | Unchanged |

The span name is not redacted: do not put content in it. If a span cannot be redacted, it is dropped, an error is logged once and `CustodySpanExporter.dropped_spans` counts it (fail closed). The dropped-attributes counters of the original span are not carried over.

Guarantee: everything that reaches ctxflow went through the custody. ctxflow does not change what other exporters of the same provider receive; for those, set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`). This holds in "processors only" mode (`attach`, or `init()` on an existing provider) too.

## Edge worker (`ctxflow-edge-worker`)

One process per role, chosen by subcommand: `ctxflow-edge-worker <subcommand>`. Subcommands: `usage`, `check` (healthcheck of the core connection), `observe index` and `observe source`. Its own README (`packages/worker/README.md`) is the short reference for the customer. The image (Python slim, non-root user 10001; the Dockerfile is `packages/worker/Dockerfile`) is on GHCR (`ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0`, amd64 and arm64) or you can build it from the repository root:

```sh
docker build -f packages/worker/Dockerfile -t ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 .
docker run --rm ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 usage      # default command
```

Common configuration (environment only):

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error` |
| `CTXFLOW_WORKER_STATS_INTERVAL_S` | `30` | Seconds between stats log lines |

Logs are one JSON object per line on stderr (`ts`, `level`, `logger`, `msg` and fields). They carry counts and ids, never span content. `SIGTERM` and `SIGINT` stop the worker gracefully: it finishes what is buffered, flushes its spans and exits 0. A bad variable exits with code 2 and a message.

### `usage`

Answers one question per turn: did the agent use the context items it retrieved? It receives the content-bearing copy of the traces over OTLP/HTTP, compares the answer with the text of each retrieved item, and emits one `ctxflow.usage` span per turn with item ids, scores, used flags, method (`lexical-overlap-v1`), threshold and `complete`. **No text is emitted**: the text is dropped as soon as the turn is scored, and the span goes through `ctxflow_otel.init()` with custody forced on.

```sh
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # where ctxflow.usage spans go (collector or core)
export CTXFLOW_HMAC_KEY=...                                # optional, as in any ctxflow-otel process
ctxflow-edge-worker usage                                  # receiver on 127.0.0.1:4319
```

**Security.** The receiver (`POST /v1/traces`, protobuf or JSON, gzip; `GET /healthz` returns the counters) has **no authentication** and receives raw prompts and documents. It binds to `127.0.0.1` by default. In a container set `CTXFLOW_WORKER_USAGE_HOST=0.0.0.0` and publish the port only on a private network or loopback; never expose it. Uploads need `Content-Length` (chunked gets 411), at most 8 posts are handled at once (503 beyond), and `GET /healthz` returns 503 if the sweeper stalls. This text must not reach ctxflow: only the worker may receive it.

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_USAGE_HOST`, `_PORT` | `127.0.0.1`, `4319` | Receiver address |
| `CTXFLOW_WORKER_USAGE_MAX_BODY_BYTES` | 16 MiB | Largest request body, compressed and decompressed |
| `CTXFLOW_WORKER_USAGE_THRESHOLD` | `0.2` | Score at or above which an item counts as used |
| `CTXFLOW_WORKER_USAGE_SETTLE_S` | `8` | Quiet time before a turn with a root span is scored: covers the app's batch span processor delay plus the collector batch |
| `CTXFLOW_WORKER_USAGE_IDLE_TIMEOUT_S` | `30` | A trace with no new span for this long is scored as incomplete |
| `CTXFLOW_WORKER_USAGE_BUFFER_TTL_S` | `300` | A trace older than this and still not ready is dropped |
| `CTXFLOW_WORKER_USAGE_BUFFER_MAX_TRACES`, `_MAX_BYTES` | `1000`, 64 MiB | Buffer limits (memory estimate, ids included); the least recently updated trace is dropped, and its later spans are dropped too |
| `CTXFLOW_WORKER_USAGE_BUFFER_MAX_TRACE_BYTES` | 8 MiB | Cap per trace: past it, new text is dropped and the turn is incomplete |

How it works:

- **Turn = trace.** The root is the span with no parent in the trace, a remote parent, or (as fallback) an AGENT span, so traces continued from another service work. The answer is the root's plain-text `output.value`; if that is JSON (often a whole agent state, which would inflate scores) or missing, the output of the last model span (`llm.output_messages.*`, `gen_ai.output.messages`, `gen_ai.completion.*`). Items are the `retrieval.documents.*` and `reranker.output_documents.*` entries (OpenInference) and `gen_ai.retrieval.documents` (OTel GenAI) with an id and a text, deduplicated by id. Limits: a trace that holds several user turns, or several parallel LLM calls, is scored as one turn against one answer (the last model output); keep one turn per trace.
- **Buffer.** Only the relevant text of each span is kept, in memory, with the limits above. A trace is scored once it has a root span and `SETTLE_S` passed with no new span, or after `IDLE_TIMEOUT_S` without spans. `complete` is true when a root was seen, nothing was truncated, and `found_retrievals >= expected_retrievals` (retrieval and reranker spans; a span counts as found if it has item text or no items) with text for every item. An incomplete span has status ERROR. Traces with no answer text are skipped. Spans of an already scored or dropped trace are ignored and counted. `ctxflow.usage` spans that come back are ignored (loop guard).
- **Method.** `lexical-overlap-v1`: share of the answer's word 3-grams found in the item text, lowercase and without accents; used when `score >= threshold`. It cannot tell paraphrase from non-use, so read a low score as "no overlap detected", not as "ignored".
- **Counters** (logged every `STATS_INTERVAL_S`, on stop, and at `/healthz`): spans received, spans whose text was removed upstream (`content_stripped`: custody markers and no text; one warning is logged per 5 minutes telling to set `CTXFLOW_CUSTODY=collector` in the app), buffered traces and bytes, evaluated, incomplete, skipped, emit errors, dropped by capacity and by TTL, late spans and evaluation p95.

### `observe index` (levels N1 and N2)

`ctxflow-edge-worker observe index [--once]` polls an index in Postgres/pgvector and emits one `index.change` span per chunk that was added (`insert`), removed (`delete`) or whose version or C1 keys changed (`update`). Spans go to the OTLP exporter (`OTEL_EXPORTER_OTLP_*`) with custody forced on. N1 cannot see a text change that does not change the version; that is the limit of the level. At N2 the same change gives an `update`: the view also exposes `text_hash`, and the fingerprint of a chunk is the hash of (`text_hash` + version + C1) instead of (version + C1).

**The worker reads a view, never the table.** (Run it in Docker: [docs/quickstart.md](docs/quickstart.md#observers).) `ctxflow-edge-worker observe index --print-view [--adapter NAME]` prints, from the adapter, the SQL of a view that exposes only `id`, `version` and one text column per mapped C1 key (JSON paths are resolved in the view and only a string, number or boolean comes out). The script runs `DROP VIEW IF EXISTS` (no `CASCADE`) and then `CREATE VIEW` in one transaction (a failed `CREATE` keeps the old view), because `CREATE OR REPLACE VIEW` fails when a column is added, removed or renamed; the drop also removes the grants, so the `GRANT` is run again after each change. The customer reviews it, creates it, and grants the worker's role `SELECT` on **the view only**; the role has no privilege on the base table, so no adapter can reach chunk text. At level N2 the view also has a `text_hash` column: `encode(sha256(convert_to(<text_column>, 'UTF8')), 'hex')` (PostgreSQL 11 or later, no extension). The database computes it, so the text never leaves it, and the customer can read that one line in the reviewed SQL.

An adapter is a declarative YAML file validated by `ctxflow_semconv.adapter_schema()` (`kind: index`): `table` (base table, used only to generate the view), `view`, `id_column`, `version_from`, C1 mapping (`column` / `path` / `regex` / `const`), level, optional `text_column` and a **connection name**. It never holds credentials or code. Adapters come from a local directory (no signature, reloaded when a file changes) or from the control plane (signed; see *Adapters from the control plane* below). They are treated as untrusted:

- Before each poll the view is resolved (`to_regclass`, same `search_path` as the SELECT) and checked: it must be a view or materialized view (a table is refused), and the columns the observer reads must exist and be text (at N2 this includes `text_hash`). No mapping may use the `text_column`, which is required at N2 and is only used to generate the view.
- At N2 a `text_hash` that is not 64 lowercase hex characters is dropped and counted in `dropped_values`; the event then has no `ctxflow.observe.text_hash`.
- Every value is capped at 256 characters; longer values are dropped and counted (`dropped_values` in the log). `regex` is bounded (200 chars) and runs in the worker with a timeout.
- Duplicate ids are counted (`duplicate_ids`); the row with the smallest fingerprint wins, so the result does not oscillate.
- The connection has `connect_timeout` 10 s and `statement_timeout` 60 s.
- The observer's tracer has explicit attribute limits and an always-on sampler (`OTEL_*` limits and `OTEL_TRACES_SAMPLER` are ignored), and a batch fails if any span lost or changed an attribute.

```yaml
kind: index
name: llamaindex_deterministic
version: "1"
connection: spike          # DSN in CTXFLOW_WORKER_OBSERVE_DSN_SPIKE
level: N1
table: data_chunks_deterministic
view: ctxflow_observe_chunks
id_column: node_id
text_column: text
version_from: {column: metadata_, path: [ctxobs.source_version]}
c1:
  ctxflow.source_id: {column: metadata_, path: [ctxobs.source_id]}
  ctxflow.source_version: {column: metadata_, path: [ctxobs.source_version]}
  ctxflow.id_mode: {const: deterministic}
```

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_OBSERVE_ADAPTERS` | `dir` | `dir` (local files) or `control` (the control plane) |
| `CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR` | required for `dir` | Directory with the adapter files. The worker checks it at every poll and reloads the adapters when a file is added, changed or removed; a change that does not validate is logged and the previous adapters keep running |
| `CTXFLOW_WORKER_OBSERVE_DSN_<CONNECTION>` | required per connection | DSN of a connection an adapter names. Use a role with `SELECT` only |
| `CTXFLOW_WORKER_OBSERVE_SOURCE_<CONNECTION>` | required per source connection | Root of the source a `kind: source` adapter names: a directory or a bucket name |
| `CTXFLOW_WORKER_OBSERVE_STATE_PATH` | `observe-state.sqlite` (the image: `/var/lib/ctxflow/observe-state.sqlite`, writable by the worker user) | SQLite state file; put it on a volume, one per observer process |
| `CTXFLOW_WORKER_OBSERVE_INTERVAL_S` | `60` | Seconds between polls (finite, greater than 0); recorded in each event as `ctxflow.observe.poll_interval_s` |

**Events.** Besides the C1 keys of the chunk, each span has `ctxflow.observe.{index, chunk_id, op, version, text_hash (N2 only), level, observed_at, since, poll_interval_s, config_version, event_id}` and, in a baseline, `resync=true`. `observed_at` is taken after the read. `since` is the start of the previous successful poll, so the change happened in (`since`, `observed_at`], which is the real granularity after downtime. `event_id` is a deterministic idempotency key: a poll re-emitted after a failure repeats the same ids. `config_version` is `<name>@<version>+<digest>`, the digest being the first 16 hex chars of the sha256 of the adapter canonicalized with RFC 8785 (JCS).

**Baseline (`resync`).** If the state file is missing, or the adapter's level (N1 to N2 included), table, columns, C1 mapping, connection or (at N2) text column changed, the observer emits an `insert` with `resync=true` for every existing chunk (and a `delete` with `resync=true` for chunks of an old state that are gone) instead of treating them as new publications; their `observed_at` is only an upper bound. Changes between a lost state and the baseline are not observable.

**Delivery (transactional outbox).** A poll writes its snapshot and its events (attributes, `observed_at`, `since` and `event_id` fixed) to SQLite in one transaction, then delivers them in batches of 512 and deletes each batch only after the exporter took it. Every poll drains the outbox first; if that fails, no new snapshot is read (the poll fails, exit code 1 with `--once`) and nothing is lost. A batch exported but not yet deleted is sent again with the same `event_id`, so the core dedupes. The observer's tracer is always-on (`OTEL_TRACES_SAMPLER` is ignored) and a batch fails if events and spans differ in number. State keys are namespaced `index:<name>`. The snapshot is complete per poll and held in memory: it does not scale to millions of chunks.

### Adapters from the control plane

With `CTXFLOW_WORKER_OBSERVE_ADAPTERS=control`, `observe index` and `observe source` take their adapters from `GET <CTXFLOW_CORE_ENDPOINT>/v1/adapters` (`Authorization: Bearer <CTXFLOW_API_KEY>`, the same endpoint and environment key as the collector; the key is never logged and redirects are not followed). The worker polls every `CTXFLOW_WORKER_OBSERVE_ADAPTERS_POLL_S` seconds (default 60) with `If-None-Match`; `304` changes nothing. Each observer applies only the adapters of its own `kind`, and applies a change in the running loop, without a restart: an adapter that is added is polled from the next turn, a changed one runs with its new `config_version` (a scope change gives a `resync`, as with local files), a removed one is no longer polled (its state is kept).

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_CORE_ENDPOINT` | required | Base URL of ctxflow-core |
| `CTXFLOW_API_KEY` | required | Environment API key |
| `CTXFLOW_ADAPTER_PUBLIC_KEY` | required | Ed25519 public key that signs the adapters (PEM, or base64 of the raw 32 bytes). The worker pins it; no key, no start (exit 2) |
| `CTXFLOW_WORKER_OBSERVE_ADAPTERS_POLL_S` | `60` | Seconds between control plane polls |

Trust model. Only `document` is signed (Ed25519 over the UTF-8 JCS bytes). For each adapter the worker checks `keyId` against the pinned key, verifies the signature, validates the document against the adapter JSON Schema, derives `name`, `kind` and `version` from the document (never from the envelope) and recomputes `config_version`, which must equal the envelope's. An adapter that fails any check is not applied and the previous version of that adapter keeps running; the reason is logged (`adapter rejected`, no secrets) and the other adapters go on. A failed poll (network, HTTP status, bad body) changes nothing. The last good set is saved in the state file (`adapter_set`) and re-verified on start, so a restart with the control plane down runs the last verified adapters; an empty set is not an error in this mode (the observer waits). Rotating the signing key means updating the pin and restarting; versions signed by the old key are then dropped. A connection that an adapter names still needs its `CTXFLOW_WORKER_OBSERVE_DSN_*` / `..._SOURCE_*` variable; without it the adapter is reported as `rejected` at each poll. `--print-view` reads local files only.

### `observe source` (levels N1 and N2)

`ctxflow-edge-worker observe source [--once]` polls a directory or an S3 (or S3-compatible) bucket of original documents and emits one `source.version` span per document that was published (`insert`), changed (`update`) or removed (`delete`). It uses the same state, outbox, checked export and baseline as `observe index` (state keys `source:<name>`).

- **N1** reads native metadata only: S3 `ETag`, `LastModified`, size; for a directory, mtime and size. Change detection at N1 is the change of that metadata: a directory whose files are all re-written on publication (new mtime, same bytes) shows every file as `update`. Use N2 there, or a publisher that writes only what changed.
- **N2** also computes the sha256 of the original **in the worker, inside the customer's network**; only the hash leaves (`ctxflow.source_hash`), never bytes. A directory file is read on every poll; an S3 object whose ETag and size did not change keeps its saved hash and is not downloaded again.
- **Connection.** The adapter (`kind: source`) names a connection; the worker reads its root from `CTXFLOW_WORKER_OBSERVE_SOURCE_<CONNECTION>` (a directory, or a bucket name). The adapter never carries a path outside that root, a bucket, an endpoint or a credential. S3 credentials, region and endpoint come from the standard AWS variables or credential chain of the worker (`AWS_*`, `AWS_ENDPOINT_URL` for MinIO and the like). Symbolic links of a directory are not followed.
- **Document id** (`ctxflow.source_id`) is the path relative to `prefix` (the key for S3); `id_without_suffix: true` drops the extension so it matches an ingestion that does (`politicas/vacaciones.md` becomes `politicas/vacaciones`). Two files that share an id keep the one with the smaller fingerprint and are counted (`duplicate_ids`).

```yaml
kind: source
name: policies
version: "1"
connection: policies       # root in CTXFLOW_WORKER_OBSERVE_SOURCE_POLICIES
backend: s3                # or: dir
level: N2
prefix: docs               # optional folder / key prefix
include: ["*.md", "*.pdf", "*.docx"]   # optional; `*` also matches `/`; default every document
id_without_suffix: true
```

**Events.** Each span has `ctxflow.observe.{source, op, version, level, observed_at, since, poll_interval_s, config_version, event_id}`, `ctxflow.source_id`, in a baseline `resync=true`, and what the store reported: `ctxflow.observe.etag` (S3), `ctxflow.observe.last_modified` (RFC 3339 UTC), `ctxflow.observe.size` (int) and, at N2, `ctxflow.source_hash`. `version` is the sha256 at N2, else the ETag (S3) or `<mtime_ns>:<size>` (directory). A delete carries the last metadata and hash seen. The baseline is one `insert` per existing document (and a `delete` per document of an old state that is gone), all with `resync=true`; `event_id` is deterministic as for the index. `observe source` and `observe index` read the same `CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR` and each loads only the adapters of its own `kind`. The compose example for both observers is in [docs/quickstart.md](docs/quickstart.md#observers).

## Development

Dev-only content: not needed to use ctxflow. Requires [uv](https://docs.astral.sh/uv/) >= 0.12.

### Layout

| Path | Package | What it is |
|---|---|---|
| `packages/semconv/` | `ctxflow-semconv` | Single source of truth for the contracts (C1-C7), JSON Schema and dialect maps |
| `packages/otel/` | `ctxflow-otel` | OpenTelemetry distribution for Python |
| `packages/worker/` | `ctxflow-edge-worker` | Edge worker: usage evaluator, observers, MCP gateway, connectors |

`tools/` holds dev-only scripts, not shipped in any package. `deploy/` (compose and Helm) are added with their milestones.

### Build the collector
`collector/` is the ctxflow OpenTelemetry Collector distribution, built with [OCB](https://opentelemetry.io/docs/collector/custom-collector/) from upstream core and contrib components only (no fork). Manifest: `collector/builder-config.yaml`, pinned to collector v0.165.0. Customers do not need this: run the image or the binary as in [docs/quickstart.md](docs/quickstart.md). Building from source requires Go.

```sh
make collector       # installs OCB into collector/bin and builds collector/build/ctxflow-collector
make collector-run   # runs it with the base config + generated custody config (fails if an env var is empty)
make collector-validate  # validates both files
docker build -f collector/Dockerfile -t ghcr.io/oscarrollo/ctxflow-collector:0.2.0 .   # optional, distroless
```

### Compatibility and releases

Tested on 2026-11-21: install of the built wheels in a clean `uv` venv, `ctxflow_semconv.SOURCE_ID` import, `ctxflow_otel.init()` and a custody smoke (in-memory exporter behind `CustodySpanExporter`: content removed, length and HMAC kept). Every row had the `[mcp]` extra installed; versions are the ones the resolver picked, except the last row, which pins every minimum.

| Python | opentelemetry-sdk | opentelemetry-instrumentation | mcp | openinference-instrumentation-mcp | Result |
|---|---|---|---|---|---|
| 3.12 | 1.40.0 | 0.61b0 | 1.30.0 | 1.3.3 | pass |
| 3.12 | 1.45.2 | 0.66b2 | 1.30.0 | 1.3.3 | pass |
| 3.13 | 1.40.0 | 0.61b0 | 1.30.0 | 1.3.3 | pass |
| 3.13 | 1.45.2 | 0.66b2 | 1.30.0 | 1.3.3 | pass |
| 3.13 | 1.40.0 | 0.61b0 | 1.9.0 | 1.3.0 | pass (all minimums) |

Ingestion extras, tested on 2026-11-22 the same way (built wheels, clean `uv` venv, `ctxflow_otel.init()`, then the `examples/ingest` scenario (repository only): v1, v1 again, v2, v3, in default and deterministic id mode, with the `ctxflow_semconv` and `ctxflow-otel` 0.2.0 wheels; `opentelemetry-sdk` 1.45.2, `opentelemetry-instrumentation` 0.66b2). Pass means: C1 (`source_id` and `source_version`) on 100 % of the chunks, 100 % of the re-ingested chunks keep their id in deterministic mode, no content in any span (custody check) and no ingest span from another tracer.

| Extra | Python | Library versions | Result |
|---|---|---|---|
| `[llamaindex]` | 3.12 | llama-index-core 0.14.0 (minimum) | pass |
| `[llamaindex]` | 3.12 | llama-index-core 0.14.26 (latest) | pass |
| `[llamaindex]` | 3.13 | llama-index-core 0.14.0 (minimum) | pass |
| `[llamaindex]` | 3.13 | llama-index-core 0.14.26 (latest) | pass |
| `[unstructured]` | 3.12 | unstructured 0.27.1 (minimum published), unstructured-ingest 1.12.0 (minimum) | pass |
| `[unstructured]` | 3.12 | unstructured 0.27.37, unstructured-ingest 1.12.11 (latest) | pass |
| `[unstructured]` | 3.13 | unstructured 0.27.1 (minimum published), unstructured-ingest 1.12.0 (minimum) | pass |
| `[unstructured]` | 3.13 | unstructured 0.27.37, unstructured-ingest 1.12.11 (latest) | pass |
| `[docling]` | 3.12 | docling 2.151.1, llama-index-core 0.14.26, llama-index-readers-docling 0.6.0, llama-index-node-parser-docling 0.6.0 (latest) | pass |
| `[docling]` | 3.13 | not tested | not tested |
| `[docling]` | any | docling older than 2.151.1 | not tested |

The `[unstructured]` rows use the Markdown path (`unstructured[md]`, `strategy=fast`, `by_title` 500/150) into a local directory; PDF and DOCX are not covered. Docling pulls torch, so it ran once, on Python 3.12, with the latest versions only (`DoclingReader` and `DoclingNodeParser` through the LlamaIndex extra). Other combinations are not tested. `ctxflow-otel` requires `ctxflow-semconv>=0.2,<0.3`; the version of each package is only in its `pyproject.toml`, and `make gen` writes the `ctxflow-semconv` version into the generated files (`SEMCONV_VERSION` in TS, schema `$id`, `content-keys.json`). Bump it, run `make gen` and commit both.

Release to TestPyPI (the upload is manual; there is no publish job in CI):

```sh
make build                                  # wheels and sdists in dist/, then `twine check`
UV_PUBLISH_TOKEN=pypi-... make publish-test # uv publish to https://test.pypi.org/legacy/
# verify in a clean venv (deps come from PyPI, ctxflow from TestPyPI)
uv venv /tmp/v && uv pip install --python /tmp/v/bin/python --default-index https://test.pypi.org/simple/ --index https://pypi.org/simple/ --index-strategy unsafe-best-match ctxflow-otel==0.2.0
/tmp/v/bin/python -c "from ctxflow_semconv import SOURCE_ID"
```

A version can be uploaded only once per index: bump it before the next upload.


### Run locally

```sh
make install     # uv sync --all-packages
make check       # lint + format check + mypy --strict + generated files up to date
make fmt         # fix lint and format
make gen         # regenerate the semconv outputs from the registry
make validate-spike  # validate the ctxobs spike spans (Postgres in Docker) against the contracts
```

CI runs `make check` on Python 3.12 and 3.13 on every push to `main` and on every pull request, plus the collector validation.

### Code quality

`make check` covers types, lint and format. `make quality` measures what it does not see and ratchets it against `quality-baseline.json`:

| Metric | Tool (pinned) | Goal |
|---|---|---|
| Duplicated code (clones, % of lines) | jscpd 5.4.3 (`npx`, needs Node) | < 3 % |
| Missing docs | ruff `D1`, google convention | 0 |
| Excess docs (docstring > 15 lines or longer than its code) | `tools/quality.py` (AST) | 0 |
| Probable bugs | ruff `B`, `SIM`, `PL`, `RUF`, `PERF` | 0, or suppressed with a reason on the line |
| Complexity | ruff `C901`, max 10 | 0 |
| Dead code | vulture, confidence >= 80 | 0 |
| Vulnerable dependencies | pip-audit on the locked set | 0 high or critical |

Scope: `packages/*/src`, `tools/`, `examples/`. Generated files (`_generated.py`, `generated/`) and `tests/` are excluded (tests are not held to docs and duplication rules). The extra ruff rules run in a separate `ruff check --select ...` call, so `make lint` is unchanged. pip-audit reports no severity, so any new advisory ID fails the run.

- `make quality`: fails if any count is higher than the baseline or a new advisory appears. Prints the delta and the goal per metric. Writes `quality-report.json` (gitignored).
- `make quality-update`: rewrites the baseline, only when no count went up.
- CI (`make quality-ci`) also fails if the baseline is higher than the actual numbers: lower it in the same PR.

Rule for agents (boy scout): in every task, do not raise any number. Fix the findings in the files you touch and lower the baseline in the same PR (`make quality-update`). When a metric reaches its goal, the goal becomes a hard limit.
