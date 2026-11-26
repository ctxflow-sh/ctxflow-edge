# ctxflow quickstart

From zero to a first trace in ctxflow-core. You do not need a checkout of this repository, only Python 3.12+ and, for the collector, Docker or the release binary.

You need two values from ctxflow-core (see the core onboarding guide): the **core URL** (for example `https://core.example.com`) and a **project API key**. The examples call them `CORE_URL` and `API_KEY`.

## 1. Choose a topology

| | A. SDK → collector → core (recommended) | B. SDK → core directly |
|---|---|---|
| Where the SDK sends | `http://<collector-host>:4318` (no key in the app) | `CORE_URL` (the key is in the app) |
| API key lives in | the collector only | every app that exports |
| Optional content custody | in the SDK (`CTXFLOW_CUSTODY=on`) or in the collector (custody config) | the SDK only (`CTXFLOW_CUSTODY=on`) |
| Extra process | one collector per network | none |

Both use the same SDK and the same agent code. Only the environment variables change.

**Text and custody.** By default the text leaves (ADR-014): prompts, answers, chunk text, tool results and exceptions reach the core, so it can show where an answer comes from. No HMAC key is needed. Custody is an option, chosen with `CTXFLOW_CUSTODY` in the app:

| `CTXFLOW_CUSTODY` | Text | Chunk ids | Text hashes, `source_hash`, data and action hashes (`ctxflow_otel.content_hash`) | Usage span | `CTXFLOW_HMAC_KEY` |
|---|---|---|---|---|---|
| `off` (default) | leaves | as stored | sha256 (keyed `k:<key id>:<hex>` with a key, so they equal the custody values) | yes, without a key | optional |
| `on` | removed in the SDK | HMAC | HMAC | only with a key | required: without it no chunk ids, hashes or usage span leave (the SDK warns once at startup) |
| `collector` | removed in your collector (custody config, section 4A) | HMAC; ingestion without the key in the SDK emits no `ctxflow.chunks.ids` (set the key in the ingestion process too for lineage) | HMAC with a key, else recomputed by the collector from the text on the span or removed | scored by the collector | required in the collector (the custody config does not start without it); in the app it keys ids and hashes at ingestion (the SDK warns once at startup without it); a collector with the default config drops these spans and warns |

Only custody needs a key (ADR-014). Create it with `openssl rand -hex 32`; ingestion, agent and collector must use the same one. The SDK declares its mode to the core (`ctxflow.custody.mode` on the resource) and, when a key is set, its key id (`ctxflow.custody.key_id`: 8 hex of an HMAC of a constant, not secret), so the core shows whether a key is configured and detects a different key between ingestion and agent. `ctxflow-otel check` prints the key id of a host (section 6). Without a valid key the core answers `401 Unauthorized`: this is expected, and the exporter only logs it.

## 2. Install the SDK

Release 0.2.0 goes to TestPyPI first, and to PyPI after the first partner feedback. From TestPyPI, dependencies come from PyPI, so keep it as an extra index:

```sh
pip install -i https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple ctxflow-otel==0.2.0
```

`ctxflow-otel` 0.2.0 pulls `ctxflow-semconv` 0.2.x. Once on PyPI: `pip install ctxflow-otel`.

From local wheels (`ctxflow_semconv` and `ctxflow_otel`, both in the folder `dist`):

```sh
pip install --find-links dist ctxflow-otel
```

`--find-links` adds the folder; pip still needs PyPI for the other dependencies. Do not use `--no-index` unless you also have all dependencies as local wheels.

## 3. The minimal agent

Save as `agent.py`. It uses a fake LLM, so it needs no model key.

```python
import ctxflow_otel
from opentelemetry import trace

provider = ctxflow_otel.init()  # identity + usage, exporter from OTEL_* variables
tracer = trace.get_tracer("my-agent")


def fake_llm(prompt: str) -> str:
    with tracer.start_as_current_span("chat fake-model") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.prompt", prompt)  # with custody: only length/HMAC leave
        return "Hello!"


with ctxflow_otel.conversation("conv-1", user_id="u1", turn=0):
    fake_llm("Hi, who are you?")
provider.shutdown()  # flush before the process exits
```

`conversation(id, user_id=..., session_id=..., turn=...)` sets the identity on every span started inside it. Values must be non-empty, at most 256 characters; `turn` is an integer >= 0.

<a id="identity"></a>

### Identity: conversation and user (signal S2)

The core links turns to a conversation and a user through `session.id` (or `gen_ai.conversation.id`) and `user.id` on the spans. `ctxflow_otel.conversation(...)` sets them for every span inside the `with` block. Without them the core still shows the turns (S1), but it cannot group them by conversation or attribute tool calls to a user (metric M4). If your framework already sets these attributes, you do not need `conversation(...)`.

### Instrument retrieval, tools and the answer (RAG)

The minimal agent shows only a model call. To see which documents the agent retrieved, whether it used them, tool failures and tokens, the turn needs this shape: one trace per user turn, with a root span `agent.turn`, a retriever span, a tool span and a model span. `rag_agent.py` below is a complete example with a fake LLM (about 50 lines). It uses the public constants of `ctxflow_semconv` (imported as `sc`); there are no other helpers.

```python
import json

import ctxflow_otel
import ctxflow_semconv as sc
from opentelemetry import trace

provider = ctxflow_otel.init()
tracer = trace.get_tracer("my-rag-agent")
# (source id, source version, original document as indexed, chunk text)
KB = [
    (
        "kb/shipping",
        "v3",
        b"# Shipping\nShipping takes 3 to 5 days.\n",
        "Shipping takes 3 to 5 days.",
    ),
    ("kb/warranty", "v1", b"# Warranty\nTwo years.\n", "Two years."),
]


def answer(question: str) -> str:
    with tracer.start_as_current_span(sc.AGENT_TURN_SPAN) as turn:  # one trace = one turn
        turn.set_attribute("openinference.span.kind", "AGENT")
        with tracer.start_as_current_span(sc.RETRIEVAL_SPAN) as span:
            span.set_attribute("openinference.span.kind", "RETRIEVER")
            for i, (doc_id, version, original, text) in enumerate(KB):
                digest = ctxflow_otel.source_hash(
                    original
                )  # hash of the whole original (HMAC with a key); None: custody and no key
                keys = {sc.SOURCE_ID: doc_id, sc.SOURCE_VERSION: version}
                meta = json.dumps(keys | ({sc.SOURCE_HASH: digest} if digest else {}))
                span.set_attribute(sc.RETRIEVAL_DOC_ID_FMT.format(i=i), doc_id)
                span.set_attribute(f"retrieval.documents.{i}.document.content", text)
                span.set_attribute(sc.RETRIEVAL_DOC_SCORE_FMT.format(i=i), 0.9 - i / 10)
                span.set_attribute(sc.RETRIEVAL_DOC_METADATA_FMT.format(i=i), meta)
        try:  # an exception inside the span sets its status to ERROR: that marks the failure
            with tracer.start_as_current_span(f"{sc.OPERATION_EXECUTE_TOOL} order_status") as tool:
                tool.set_attribute("openinference.span.kind", "TOOL")
                tool.set_attribute(sc.TOOL_NAME, "order_status")
                raise TimeoutError("order service down")
        except TimeoutError:
            pass
        with tracer.start_as_current_span("chat fake-model") as llm:
            llm.set_attribute("gen_ai.operation.name", "chat")  # marks the span as a model call
            llm.set_attribute("gen_ai.request.model", "fake-model")
            llm.set_attribute("gen_ai.usage.input_tokens", 120)
            llm.set_attribute("gen_ai.usage.output_tokens", 18)
        reply = "Shipping takes 3 to 5 days."  # fake LLM answer
        turn.set_attribute(
            "output.value", reply
        )  # plain-text answer: usage compares it with the items
        return reply


with ctxflow_otel.conversation("conv-rag-1", user_id="u1", turn=0):
    answer("How long does shipping take?")
provider.shutdown()
```

What each part does:

- **Root `agent.turn`** (`openinference.span.kind=AGENT`): `output.value` is the plain-text answer. The SDK compares it with the retrieved documents when the turn ends (next section). Without it the turn is skipped.
- **Retriever span** (`retrieval`, kind `RETRIEVER`): `retrieval.documents.N.document.{id,content,score,metadata}`. `metadata` is a JSON string with `ctxflow.source_id`, `ctxflow.source_version` and `ctxflow.source_hash` (next section). `content` (the text) leaves with the default; with custody it never leaves your process.
- **Tool span** (`execute_tool <name>`, kind `TOOL`, `tool.name`): the failure is the **span status ERROR**. An exception that leaves the `with tracer.start_as_current_span(...)` block sets it for you; otherwise call `span.set_status(StatusCode.ERROR)`. `ctxflow.tool.status` (`OK` or `ERROR`) is **optional**: the core reads it first if present, and falls back to the span status. You do not need it.
- **Tokens and model**: on the model span set `gen_ai.operation.name` (`chat`, `text_completion` or `generate_content`), `gen_ai.request.model` (or `gen_ai.response.model`) and `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens`. The core recognizes a model call by `gen_ai.operation.name`; without it the usage attributes are ignored and the turn shows tokens and model as "n/a".

<a id="usage-sdk"></a>

### Usage analytics in the SDK (signal S7)

When a turn ends (its local root span: no parent, or a parent in another process), the SDK compares the answer with the text of the items the turn retrieved and emits one `ctxflow.usage` span with **ids and scores only**. The text is read in your process (with custody, before it is removed). Nothing else to install: it works with `CTXFLOW_CUSTODY=off` (default) and `on`, with `init()`, `attach()` and `ctxflow-instrument`.

- **Method**: `lexical-overlap-v1`: the share of the answer's word 3-grams (lowercase, no accents) that also occur in the item. An item counts as used at a score of 0.2 or more. Items without text are not scored and the turn is marked incomplete.
- **Where the items come from**: retriever spans with OpenInference (`retrieval.documents.N.document.*`) or OTel GenAI (`gen_ai.retrieval.documents`) attributes, from your own code or an instrumentation in the same process. The answer is the plain-text `output.value` of the root span, or the output of the last model span (OpenInference, OTel GenAI or OpenLLMetry). For retrieval in **another process** (an MCP server), the agent scores the **result of the retrieval tool**: mark that tool span with `ctxflow.retrieval.tool=true` (or list the tool name in `CTXFLOW_USAGE_RETRIEVAL_TOOLS`), and make the result JSON with a list of `{id, text}` objects (also under `documents`, `results`, `items` or `chunks`, or inside the text of an MCP `CallToolResult`). Only entries with an id **and** a text count. The result of any other tool is never read: an order list is not retrieved context.
- **Settings**: `CTXFLOW_USAGE=off` disables it (default `on`). With `off` the usage span needs no key (chunk ids as stored). With `on` it needs `CTXFLOW_HMAC_KEY`: its chunk ids are keyed pseudonyms, and without a key it is not emitted. `CTXFLOW_USAGE_RETRIEVAL_TOOLS` lists retrieval tool names (comma separated). `CTXFLOW_USAGE_THRESHOLD` sets the score, above 0 and up to 1, from which an item counts as used (default `0.2`). With `CTXFLOW_CUSTODY=collector` the SDK does not score: the text goes to your collector and its `usage` processor scores there (see [Usage analytics for third-party instrumentation](#usage-collector)).

Each retrieval span also gets, from the same moment, the identity of what the vector store returned: `ctxflow.retrieval.item_ids` (each chunk id: as stored with `off`, its keyed pseudonym with `on`), `ctxflow.retrieval.item_hashes` (hash of the text after Unicode NFC and one space per whitespace run: HMAC-SHA256 with your `CTXFLOW_HMAC_KEY`, else plain sha256 with `off`) and `ctxflow.retrieval.item_verifiable` (false for an item with neither id nor text). They are measured on the retriever span, so before any reranker, compressor or snippet step that runs after it. A retriever that wraps a compressor reports what it returns.

The ingestion extras give the write side the same identity: `ctxflow.chunks.ids` with `ctxflow.chunks.text_hashes` (same hash as `item_hashes`, over the chunk text as stored) on the chunk, embed and upsert spans, and `source_id`, `source_version` and `source_hash` on every document read, changed or not. Example: `examples/usage/ingest_and_read.py` (`ingest` and `read` steps, the same mode and `CTXFLOW_HMAC_KEY` in both).

> **With custody (`CTXFLOW_CUSTODY=on`) chunk ids and hashes need your key (`CTXFLOW_HMAC_KEY`).** With the default `off` none of this applies: ids leave as stored and hashes are sha256 (HMAC with a key). Chunk ids can derive from the text (Unstructured's default id is a hash of filename, text, page and position), so no id leaves your process as the vector store holds it. Every exported chunk id is its **pseudonym under your key** (`k:<key id>:<64 hex>`, HMAC-SHA256): `ctxflow.chunks.ids`, `ctxflow.retrieval.item_ids`, the ids of `ctxflow.usage` and the `retrieval.documents.N.document.id` attributes (replaced in place, also the reranker and input/output document variants). The ingestion pipeline and the agent must use the **same key**, or ids and hashes do not match. `source_id` (the document path or name) stays readable. Every value made with your key carries its key id (`k:<key id>:...`), so a collector in front of the core recognizes it and never hashes it a second time. **Without a key there are no chunk ids at all**: retrieved items are not verifiable by id, the per-chunk lineage (stale context, "never retrieved") and `ctxflow.usage` are not emitted, and the document id attributes are removed (`item_ids` becomes empty strings with `item_verifiable` false). Set the key for any of these signals; the SDK logs one warning at startup when custody is `on` or `collector` and the key is missing (none with `off`).

A complete example with local and MCP retrieval: `examples/usage/rag_agent.py` (`python rag_agent.py local` or `mcp`).

<a id="source-hash"></a>

#### Source identity: `source_id`, `source_version` and `source_hash`

Each retrieved item has to say which document it comes from and which state of it:

| Key | Meaning |
|---|---|
| `ctxflow.source_id` | Stable id of the **original document** in its source system (for example its path relative to the document root) |
| `ctxflow.source_version` | Version in which the current content of the document first appeared (your own label; it identifies the item in the core catalog) |
| `ctxflow.source_hash` | Hash of the **original document as it was indexed**: `ctxflow_otel.source_hash(original_bytes)` (a string is its UTF-8 bytes). With your `CTXFLOW_HMAC_KEY` it is the keyed HMAC-SHA256 `k:<key id>:<64 hex>` (store it exactly as the function returns it); without a key and with `CTXFLOW_CUSTODY=off`, the plain sha256 (64 hex). The bytes are hashed as they are, with no normalization. It is the hash of the whole original file, not of the chunk text. With custody and without a key it is **not emitted** (`source_hash` returns `None`): never an unkeyed sha256 |

`source_hash` is what lets ctxflow tell whether the agent was working with stale context (contract C6). With a key, the SDK uses a `source_hash` it finds in metadata only if it carries your key id; any other value (for example a plain sha256 from an earlier run without a key) is recomputed from the document. Hash the **original file bytes** with `ctxflow_otel.source_hash`, in the ingestion pipeline and anywhere you set it by hand, **with the same key (or no key) and the same mode** everywhere: if you hash something else (the parsed text, the chunk) or use another key, every item will look `stale · hash_mismatch`. The ingestion extras do it for you (`source_hash` on `ingest.parse`, `ingest.chunk`, `ingest.embed`, `ingest.upsert` and in the chunk metadata; with custody only with a key). **Stable ids.** Chunk ids (with `CTXFLOW_DETERMINISTIC_IDS=on`) and source ids stay the same across runs when the document has a filename or a document id (`CTXFLOW_SOURCE_ROOT`, `ctxflow.source_id`, `id_`) or when a `source_hash` exists (a key, or `off`): ids that would come from the text are derived from that hash (with custody only from the keyed one, never from a plain digest). With custody and without a key, a document with neither gets a random id per run (re-ingesting it is not idempotent), and ids never follow the content: the same file name and chunk position give the same id even if the text changed, so give each version of a document its own `source_version`. A document without an explicit version gets a label derived from that hash (`k:<key id>:<12 hex>` with a key, `h:<12 hex>` without), or `unversioned` with custody and no key: set `source_version()` or `CTXFLOW_SOURCE_VERSION` to version your documents. Set it **when you index** and keep it in the chunk metadata, so the retriever can return it.

Without `ctxflow.source_hash` every retrieved item shows C6 as `unknown` with reason `no_item_hash`. Put it in the retriever span metadata, as above: the SDK ingestion extras of `ctxflow-otel` for LlamaIndex, Docling and Unstructured already stamp it in the chunk metadata when they parse the original file.

Using LangChain or LlamaIndex? With the OpenInference instrumentation (`openinference-instrumentation-langchain` or `-llama-index`, calling its `Instrumentor().instrument()` after `ctxflow_otel.init()`) these spans, with these attributes, are created for you. You only add the identity (`ctxflow_otel.conversation(...)`) and, for the catalog and C6, the `ctxflow.source_id`, `ctxflow.source_version` and `ctxflow.source_hash` keys in the document metadata.

## 4A. Topology A: SDK → collector → core

<a id="custody"></a>

> **Custody in topology A.** With the default (`CTXFLOW_CUSTODY=off` in the app, the default collector config) the text passes the collector to the core, and the SDK and the collector score usage (the SDK one first; the collector skips a trace already scored). For custody in your network, run the collector with the custody config (below) and set `CTXFLOW_CUSTODY=collector` **in the app**: the SDK leaves the text to **your own** collector, which removes it per dialect before the core (the SDK logs a warning as a reminder). Set it only when the app exports to your collector, in a private network, and prefer `collector` over `off` with the custody config (with `off` the collector still pseudonymizes every id and keeps no unkeyed hash, but without a key in the app it has to drop the source and chunk text hashes it cannot recompute). For custody in the app itself use `on`. Values: `off` (default), `on`, `collector`. Any other value is an error: `init()` raises `ValueError` and stops the app, while with `ctxflow-instrument` the app starts **without telemetry** and the error is only in its log, so look there if no data arrives. **Fail-closed:** with `collector`, if the app's exporter carries a ctxflow API key (`Bearer ctx_...` in `OTEL_EXPORTER_OTLP_HEADERS`) or points at a `*.ctxflow.sh` host, the SDK ignores `collector`, removes the text itself (mode `on`) and logs an error; any other public host only gets a warning (your collector may have a public name).

<a id="usage-collector"></a>

### Usage analytics for third-party instrumentation (collector)

If the app is instrumented by someone else's library (OpenInference for LangChain or LlamaIndex, OTel GenAI, OpenLLMetry) and does **not** run the ctxflow SDK, the collector scores usage (signal S7) for you. The `usage` processor of the gateway config groups the spans of each trace, takes the answer and the retrieved items out of the same attributes the SDK reads, computes the same score (`lexical-overlap-v1`, same threshold, same shared conformance vectors) and emits the `ctxflow.usage` span (ids, scores, flags). With the custody config the custody chain then removes the text, so the core never receives it. Nothing to install: the processor is in the image and in `make collector`, and both configs list it (the custody config before the custody chain).

- **Set in the app:** with the custody config, `CTXFLOW_CUSTODY=collector` if the app runs the ctxflow SDK for identity only (see the box above); with no SDK, nothing. Point the app's OTLP exporter at the collector (`http://collector:4318`). The app must send the text: if something strips it before the collector, the turn is reported as not evaluated (`no_text`), never as scored.
- **Skipped when the SDK already scored it:** a trace that carries a `ctxflow.usage` span is not scored again. Apps with the ctxflow SDK need nothing here.
- **Chunk ids:** with the default config they leave as stored (`usage.ids: plain`). With the custody config the collector replaces every document id by its HMAC under `CTXFLOW_HMAC_KEY` (the same value the SDK sends) in the spans and in the usage span; no raw id leaves it, and without a key no usage span is emitted.
- **Not created here:** the per-item ID and hash of the read side (`ctxflow.retrieval.item_ids`, `item_hashes`) come from the SDK. The custody config re-keys an `item_hashes` the SDK sent (recomputed from the item text still on the span), but never creates one, so third-party spans give usage (S7) but no hash join for the index.
- **When the score arrives:** after the root span ended and the trace was quiet for `settle` (8 s), or after `idle_timeout` (30 s) without a root (the turn is then marked incomplete). Memory is bounded (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); a trace evicted for size is never scored, and a turn that hit the per-trace limit is marked incomplete. Set `usage.enabled: false` in `config.gateway.yaml` to turn it off, or `usage.threshold` to change the cut (default 0.2).

### Run the collector

Two configs: the **default** (`/etc/ctxflow/config.yaml`, `config.gateway.yaml`) passes the text to the core; the **custody config** adds `/etc/ctxflow/custody.yaml` (`generated/custody.yaml` in the repository) and removes the text and raw ids in your network. The collector reads these variables:

| Variable | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Core base URL, for example `https://core.example.com` (use https outside local tests, see section 5) |
| `CTXFLOW_API_KEY` | Project API key. Sent as `Authorization: Bearer <key>` |
| `CTXFLOW_HMAC_KEY` | Custody config only. Custody key, at least 32 bytes; the custody config does not start without it. Create one with `openssl rand -hex 32` |

Ports: `4317` OTLP gRPC, `4318` OTLP HTTP, `13133` health check. The collector has no auth or TLS on these ports: run it in a private network.

**Docker image.** The release images are on GHCR (`linux/amd64` and `linux/arm64`). Pin the version tag:

```sh
docker pull ghcr.io/oscarrollo/ctxflow-collector:0.2.0
docker run -d --name ctxflow-collector --memory 512m \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -e CTXFLOW_CORE_ENDPOINT=https://core.example.com \
  -e CTXFLOW_API_KEY=API_KEY \
  ghcr.io/oscarrollo/ctxflow-collector:0.2.0
```

Custody config: add the key and both config files after the image name:

```sh
docker run -d --name ctxflow-collector --memory 512m \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -e CTXFLOW_CORE_ENDPOINT=https://core.example.com \
  -e CTXFLOW_API_KEY=API_KEY \
  -e CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)" \
  ghcr.io/oscarrollo/ctxflow-collector:0.2.0 \
  --config=/etc/ctxflow/config.yaml --config=/etc/ctxflow/custody.yaml
```

Alternative, without GHCR: build the image once from a checkout of this repository (the build runs Go inside Docker, you need no Go) and give it the same name, so the commands and the compose file work unchanged:

```sh
docker build -f collector/Dockerfile -t ghcr.io/oscarrollo/ctxflow-collector:0.2.0 .
```

The image holds both config files (`/etc/ctxflow/config.yaml`, loaded by default, and `/etc/ctxflow/custody.yaml`). The image has no shell, so check that no variable is empty before `docker run`. `--memory` is needed: the memory limiter works on a percentage of the container limit.

**Release binary.** The release archive holds `ctxflow-collector`, `config.gateway.yaml` and `custody.yaml`:

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com
export CTXFLOW_API_KEY=API_KEY
./ctxflow-collector --config config.gateway.yaml
# custody config: the collector merges two config files, so pass both
# export CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"
# ./ctxflow-collector --config config.gateway.yaml --config custody.yaml
```

(Source: `collector/config.gateway.yaml` and `collector/generated/custody.yaml` in the repository.) Check it is up (it takes a few seconds):

```sh
curl -s localhost:13133   # {"status":"Server available", ...}
```

### Docker compose

Save this as `docker-compose.yml` (it is `examples/compose/docker-compose.yml` of the repository, which also documents an optional `build:` for repository checkouts) and set `CTXFLOW_TAG` to use another image tag (default `0.2.0`):

```yaml
services:
  collector:
    image: ghcr.io/oscarrollo/ctxflow-collector:${CTXFLOW_TAG:-0.2.0}
    # Custody config: add --config=/etc/ctxflow/custody.yaml after config.yaml and set CTXFLOW_HMAC_KEY.
    command: [--config=/etc/ctxflow/config.yaml]
    environment:
      CTXFLOW_CORE_ENDPOINT: ${CTXFLOW_CORE_ENDPOINT:?set the core URL}
      CTXFLOW_API_KEY: ${CTXFLOW_API_KEY:?set the project key}
      # CTXFLOW_HMAC_KEY: ${CTXFLOW_HMAC_KEY:?set a key of at least 32 bytes}   # custody config only
    ports: ["127.0.0.1:4317:4317", "127.0.0.1:4318:4318", "127.0.0.1:13133:13133"]
    mem_limit: 512m
```

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com CTXFLOW_API_KEY=API_KEY
docker compose up -d
```

Apps send to `http://localhost:4318` (same host) or to the host name of the collector.

### Run the agent

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318   # the collector; the SDK adds /v1/traces
python agent.py   # or rag_agent.py
```

With the custody config, add `export CTXFLOW_CUSTODY=collector` to the app (box above). No API key in the app: the collector adds it. Optional: `CTXFLOW_HMAC_KEY` in the app (use the same value as the collector) gives equal hashes from both layers.

## 4B. Topology B: SDK → core directly

No collector. The key is in the app environment, as an OTLP header (spaces are URL-encoded as `%20`):

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=https://core.example.com
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20API_KEY"
python agent.py
```

The text goes to the core (default `CTXFLOW_CUSTODY=off`). For custody, the SDK is the only place where content can be removed: `export CTXFLOW_CUSTODY=on CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"` (the key is needed for chunk ids, usage and lineage). Never set `collector` here: there is no collector to remove the text (the SDK detects a ctxflow endpoint and applies `on`).

<a id="upgrade-pre-release"></a>

### Upgrading from pre-release builds: where did the edge worker go?

Pre-release builds had an edge worker (`ctxflow-edge-worker`, image `ghcr.io/oscarrollo/ctxflow-edge-worker`). It is retired (ADR-013) and is not part of 0.2.0, nor are its three jobs:

- **Usage (`ctxflow-edge-worker usage`):** the SDK scores each turn in your process, and the collector's `usage` processor scores third-party instrumentation. Remove the `worker` service and the `--config=/etc/ctxflow/worker.yaml` argument (that file is no longer in the image: the collector does not start with it).
- **Observers (`observe index`, `observe source`) and signed adapters:** ctxflow no longer reads your database or your document store. The index is observed from what writes it: the ingestion extras of the SDK (`ingest.*` spans) and the vector store client spans of OpenInference and OpenLLMetry. Remove the observer services, their SQLite state volume, the view's read-only role and `CTXFLOW_ADAPTER_PUBLIC_KEY`.
- **Health check (`ctxflow-edge-worker check`):** now `ctxflow-otel check` in the SDK (section 6).

## 5. Local testing with a local core

- **Core on plain `http://` (for example `http://localhost:3000`)**: the base collector config works as is. Only set `CTXFLOW_CORE_ENDPOINT=http://localhost:3000`. In topology B the SDK also accepts `http://`. The API key travels in clear text: local only.
- **Core on `https://` with a self-signed certificate**: the collector refuses it, because the base config keeps `tls.insecure: false` (never weakened). Add the local override as a third config file. It turns certificate verification off for the exporter only. Local tests only.

```sh
cat > config.local.yaml <<'YAML'
exporters:
  otlp_http/core:
    tls:
      insecure_skip_verify: true
YAML
```

(The same file is `collector/config.local.yaml` in the repository.) With the binary:

```sh
CTXFLOW_CORE_ENDPOINT=https://localhost:3443 \
  ./ctxflow-collector --config config.gateway.yaml --config config.local.yaml
```

With the custody config, put `--config custody.yaml` before the local file. With Docker, mount the file and pass the config paths (a core on your host is `host.docker.internal`; on Linux add `--add-host=host.docker.internal:host-gateway`):

```sh
docker run -d --name ctxflow-collector --memory 512m \
  --add-host=host.docker.internal:host-gateway \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -v "$PWD/config.local.yaml:/etc/ctxflow/config.local.yaml:ro" \
  -e CTXFLOW_CORE_ENDPOINT=https://host.docker.internal:3443 \
  -e CTXFLOW_API_KEY=API_KEY \
  ghcr.io/oscarrollo/ctxflow-collector:0.2.0 \
  --config=/etc/ctxflow/config.yaml --config=/etc/ctxflow/config.local.yaml
```

### Networking: reach the core from the container

The collector in Docker must reach `CTXFLOW_CORE_ENDPOINT`. Pick the address by where the core runs:

| Core runs | Use |
|---|---|
| Public or company URL | `https://core.example.com`. Nothing else to do |
| On the Docker host, default bridge network | `http://host.docker.internal:3310` plus `--add-host=host.docker.internal:host-gateway` (needed on Linux) |
| On the Docker host, **user-defined network** (compose, `docker network create`) | `host.docker.internal` may not be reachable from there, for example because of the host firewall. Reliable alternatives: put the core in the same network and use its service name; or on Linux run the collector with `--network host` and set `CTXFLOW_CORE_ENDPOINT=http://localhost:3310` (with `--network host`, `-p` is ignored) |

The collector health check (`curl localhost:13133`) only says the collector process is up. It stays green when the core is unreachable or rejects the key (the exporter drops the batch and the collector does not report it), and the collector image has no shell to run a probe. Run `ctxflow-otel check` (section 6) with the collector's `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` on any host that reaches the core, for example from a cron job or your monitoring.

## 6. Check that it worked

`ctxflow-otel check` (also `python -m ctxflow_otel check`; it comes with the SDK) checks a host's setup with the same variables as the app, and prints one line per check (`ok:`, `warn:` or `FAIL:`). Exit code `0` if nothing failed, `1` otherwise:

- **Config:** the `CTXFLOW_*` variables are valid (the same rules as `init()`).
- **Custody and key:** `on` and `collector` need `CTXFLOW_HMAC_KEY`. With a key it prints the key id: compare it between the ingestion, agent and collector hosts. A key shorter than 32 bytes is a warning, as is `collector` while the exporter sends to ctxflow itself.
- **Exporter:** the OTLP/HTTP traces endpoint of the SDK (`OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, their `_HEADERS` and the TLS files `_CERTIFICATE`, `_CLIENT_CERTIFICATE`, `_CLIENT_KEY`). If it is the core (topology B), the core must accept the key. Another endpoint (your collector, topology A) must accept an empty OTLP request (`2xx`; it forwards nothing). `401`, `403`, a redirect or no answer fail; another status is a warning.
- **Core (where the collector runs):** with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` set, the core must answer and accept that key.

```sh
# topology B, on the agent host
OTEL_EXPORTER_OTLP_ENDPOINT=https://core.example.com OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20API_KEY" ctxflow-otel check
# ok: config: CTXFLOW_CUSTODY=off, usage on
# ok: custody off without a key: ids as stored, plain sha256 hashes
# ok: exporter sends to the ctxflow core at https://core.example.com/v1/traces, key accepted

# topology A: the collector's settings
CTXFLOW_CORE_ENDPOINT=https://core.example.com CTXFLOW_API_KEY=API_KEY ctxflow-otel check
```

The probe sends a `text/plain` body on purpose: the core checks the key first, so a good key gets `415` and nothing is ingested or marked as used; a bad one gets `401`. A rejected key also shows in the core: the key list says "Rejected 2 min ago", and the environment waiting screen too. It also fails when `CTXFLOW_CORE_ENDPOINT` answers something that is not the ctxflow core (a proxy page, for example). A redirect is never followed, so the key never reaches another host: it fails the check. Each probe has a 10 s deadline in total. A `user:password@` in a URL is sent as Basic auth, as the exporter does, and never printed. The output never shows header values, credentials or URL query strings: errors are fixed reasons (`connection refused`, `TLS certificate not trusted`, ...), and a malformed header entry is reported by its position or name only. Like the exporter, the probe honours `HTTP_PROXY` / `HTTPS_PROXY`: an HTTP (non-TLS) proxy sees the headers, the API key included, the same as with the exporter.

Without the SDK, an empty OTLP request with a valid key proves URL and key:

```sh
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$CORE_URL/v1/traces" \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' -d '{"resourceSpans":[]}'
# 200 = accepted, 401 = wrong or missing key
```

Then run `agent.py`. The conversation `conv-1` with turn `0` appears in the core UI under your project. The read API of the core lists conversations and their turns per environment (`/api/environments/<environmentId>/conversations` and `.../turns`, signed-in session required); the exact routes are in the core onboarding guide.

Troubleshooting:

| Symptom | Cause |
|---|---|
| Agent log: `401 Unauthorized` | Missing or wrong API key (topology B: the header; topology A: `CTXFLOW_API_KEY` in the collector) |
| Collector exits at start with an error about `hmac_key` | Custody config with `CTXFLOW_HMAC_KEY` empty or shorter than 32 bytes (the default config needs no key) |
| Collector log: `x509: certificate signed by unknown authority` | Self-signed core certificate; local only: use the override (section 5) |
| Collector log: `context deadline exceeded` when exporting | The collector cannot reach the core: wrong address or network (see "Networking"). The `13133` health check stays green; `ctxflow-otel check` with the collector's settings fails |
| Collector log: `Permanent error` / `401` when exporting, or `ctxflow-otel check` prints `CTXFLOW_CORE_ENDPOINT rejected the key (401)` | Revoked or wrong key in `CTXFLOW_API_KEY`. The core key list shows "Rejected ... revoked" or "wrong secret"; a key the core does not know leaves no trace there |
| The core shows "N turns not evaluated: no text" on the usage page | Text removed before the collector's `usage` processor by an app where the SDK did not score (`CTXFLOW_CUSTODY=on` with `CTXFLOW_USAGE=off` or without a key): keep usage on in the SDK and set the key, or set `collector` with the custody config (box in section 4A) |
| Agent log: `CTXFLOW_CUSTODY=on without CTXFLOW_HMAC_KEY` (or `collector`) | Custody without a key: no chunk ids, hashes or usage per chunk. Set `CTXFLOW_HMAC_KEY` (the same everywhere) or use `CTXFLOW_CUSTODY=off` |
| No spans after the script ends | Call `provider.shutdown()` (or `force_flush()`) before exit |

## Distribution

- **SDK**: `ctxflow-otel` 0.2.0 and `ctxflow-semconv` 0.2.0, TestPyPI first (install line in section 2), PyPI after the first partner feedback. Local wheels: `make build`.
- **Image**: `ghcr.io/oscarrollo/ctxflow-collector`, tags `0.2.0` and `0.2`, `linux/amd64` and `linux/arm64`. CI builds it on every change (no push). There is no edge worker image (retired, see [Upgrading from pre-release builds](#upgrade-pre-release)).
- **Collector binaries** (Linux and macOS, amd64 and arm64): pending.
