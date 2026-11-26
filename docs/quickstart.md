# ctxflow quickstart

From zero to a first trace in ctxflow-core. You do not need a checkout of this repository, only Python 3.10+ (3.12 recommended) and, for the collector, Docker or the release binary.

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
| `on` | removed in the SDK | HMAC | HMAC | only with a key | required: without it no chunk ids, hashes or usage span leave (the SDK does not warn about it yet) |
| `collector` | removed in your collector (custody config, section 4A) | HMAC; ingestion without the key in the SDK emits no `ctxflow.chunks.ids` (set the key in the ingestion process too for lineage) | HMAC with a key, else recomputed by the collector from the text on the span or removed | scored by the collector | required in the collector; a collector with the default config drops these spans and warns |

Create a key with `openssl rand -hex 32`; ingestion and agent must use the same one. The SDK declares its mode to the core (`ctxflow.custody.mode` on the resource). Without a valid key the core answers `401 Unauthorized`: this is expected, and the exporter only logs it.

## 2. Install the SDK

Release 0.2 is on TestPyPI; the PyPI release comes after the first partner feedback. Dependencies come from PyPI, so keep it as an extra index:

```sh
pip install -i https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple ctxflow-otel==0.2.1
```

`ctxflow-otel` 0.2.1 pulls `ctxflow-semconv` 0.2.x. Once on PyPI: `pip install ctxflow-otel`.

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

When a turn ends (its local root span: no parent, or a parent in another process), the SDK compares the answer with the text of the items the turn retrieved and emits one `ctxflow.usage` span with **ids and scores only**. The text is read in your process (with custody, before it is removed). There is **no worker**: it works with `CTXFLOW_CUSTODY=off` (default) and `on`, with `init()`, `attach()` and `ctxflow-instrument`.

- **Method**: `lexical-overlap-v1`: the share of the answer's word 3-grams (lowercase, no accents) that also occur in the item. An item counts as used at a score of 0.2 or more. Items without text are not scored and the turn is marked incomplete.
- **Where the items come from**: retriever spans with OpenInference (`retrieval.documents.N.document.*`) or OTel GenAI (`gen_ai.retrieval.documents`) attributes, from your own code or an instrumentation in the same process. The answer is the plain-text `output.value` of the root span, or the output of the last model span (OpenInference, OTel GenAI or OpenLLMetry). For retrieval in **another process** (an MCP server), the agent scores the **result of the retrieval tool**: mark that tool span with `ctxflow.retrieval.tool=true` (or list the tool name in `CTXFLOW_USAGE_RETRIEVAL_TOOLS`), and make the result JSON with a list of `{id, text}` objects (also under `documents`, `results`, `items` or `chunks`, or inside the text of an MCP `CallToolResult`). Only entries with an id **and** a text count. The result of any other tool is never read: an order list is not retrieved context.
- **Settings**: `CTXFLOW_USAGE=off` disables it (default `on`). With `off` the usage span needs no key (chunk ids as stored). With `on` it needs `CTXFLOW_HMAC_KEY`: its chunk ids are keyed pseudonyms, and without a key it is not emitted. `CTXFLOW_USAGE_RETRIEVAL_TOOLS` lists retrieval tool names (comma separated). `CTXFLOW_USAGE_THRESHOLD` sets the score, above 0 and up to 1, from which an item counts as used (default `0.2`). With `CTXFLOW_CUSTODY=collector` the SDK does not score: the text goes to your collector and its `usage` processor scores there (see [Usage analytics for third-party instrumentation](#usage-collector)).

Each retrieval span also gets, from the same moment, the identity of what the vector store returned: `ctxflow.retrieval.item_ids` (each chunk id: as stored with `off`, its keyed pseudonym with `on`), `ctxflow.retrieval.item_hashes` (hash of the text after Unicode NFC and one space per whitespace run: HMAC-SHA256 with your `CTXFLOW_HMAC_KEY`, else plain sha256 with `off`) and `ctxflow.retrieval.item_verifiable` (false for an item with neither id nor text). They are measured on the retriever span, so before any reranker, compressor or snippet step that runs after it. A retriever that wraps a compressor reports what it returns.

The ingestion extras give the write side the same identity: `ctxflow.chunks.ids` with `ctxflow.chunks.text_hashes` (same hash as `item_hashes`, over the chunk text as stored) on the chunk, embed and upsert spans, and `source_id`, `source_version` and `source_hash` on every document read, changed or not. Example: `examples/usage/ingest_and_read.py` (`ingest` and `read` steps, the same mode and `CTXFLOW_HMAC_KEY` in both).

> **With custody (`CTXFLOW_CUSTODY=on`) chunk ids and hashes need your key (`CTXFLOW_HMAC_KEY`).** With the default `off` none of this applies: ids leave as stored and hashes are sha256 (HMAC with a key). Chunk ids can derive from the text (Unstructured's default id is a hash of filename, text, page and position), so no id leaves your process as the vector store holds it. Every exported chunk id is its **pseudonym under your key** (`k:<key id>:<64 hex>`, HMAC-SHA256): `ctxflow.chunks.ids`, `ctxflow.retrieval.item_ids`, the ids of `ctxflow.usage` and the `retrieval.documents.N.document.id` attributes (replaced in place, also the reranker and input/output document variants). The ingestion pipeline and the agent must use the **same key**, or ids and hashes do not match. `source_id` (the document path or name) stays readable. Every value made with your key carries its key id (`k:<key id>:...`), so a collector in front of the core recognizes it and never hashes it a second time. **Without a key there are no chunk ids at all**: retrieved items are not verifiable by id, the per-chunk lineage (stale context, "never retrieved") and `ctxflow.usage` are not emitted, and the document id attributes are removed (`item_ids` becomes empty strings with `item_verifiable` false). Set the key for any of these signals.

A complete example with local and MCP retrieval: `examples/usage/rag_agent.py` (`python rag_agent.py local` or `mcp`).

<a id="source-hash"></a>

#### Source identity: `source_id`, `source_version` and `source_hash`

Each retrieved item has to say which document it comes from and which state of it:

| Key | Meaning |
|---|---|
| `ctxflow.source_id` | Stable id of the **original document** in its source system (for example its path relative to the document root, as the source observer reports it) |
| `ctxflow.source_version` | Version in which the current content of the document first appeared (your own label; it identifies the item in the core catalog) |
| `ctxflow.source_hash` | Hash of the **original document as it was indexed**: `ctxflow_otel.source_hash(original_bytes)` (a string is its UTF-8 bytes). With your `CTXFLOW_HMAC_KEY` it is the keyed HMAC-SHA256 `k:<key id>:<64 hex>` (store it exactly as the function returns it); without a key and with `CTXFLOW_CUSTODY=off`, the plain sha256 (64 hex). The bytes are hashed as they are, with no normalization. It is the hash of the whole original file, not of the chunk text. With custody and without a key it is **not emitted** (`source_hash` returns `None`): never an unkeyed sha256 |

`source_hash` is what lets ctxflow tell whether the agent was working with stale context (contract C6). With a key, the SDK uses a `source_hash` it finds in metadata only if it carries your key id; any other value (for example a plain sha256 from an earlier run without a key) is recomputed from the document. Hash the **original file bytes** with `ctxflow_otel.source_hash`, in the ingestion pipeline and anywhere you set it by hand, **with the same key (or no key) and the same mode** everywhere: if you hash something else (the parsed text, the chunk) or use another key, every item will look `stale · hash_mismatch`. The ingestion extras do it for you (`source_hash` on `ingest.parse`, `ingest.chunk`, `ingest.embed`, `ingest.upsert` and in the chunk metadata; with custody only with a key). **Stable ids.** Chunk ids (with `CTXFLOW_DETERMINISTIC_IDS=on`) and source ids stay the same across runs when the document has a filename or a document id (`CTXFLOW_SOURCE_ROOT`, `ctxflow.source_id`, `id_`) or when a `source_hash` exists (a key, or `off`): ids that would come from the text are derived from that hash (with custody only from the keyed one, never from a plain digest). With custody and without a key, a document with neither gets a random id per run (re-ingesting it is not idempotent), and ids never follow the content: the same file name and chunk position give the same id even if the text changed, so give each version of a document its own `source_version`. A document without an explicit version gets a label derived from that hash (`k:<key id>:<12 hex>` with a key, `h:<12 hex>` without), or `unversioned` with custody and no key: set `source_version()` or `CTXFLOW_SOURCE_VERSION` to version your documents. Set it **when you index** and keep it in the chunk metadata, so the retriever can return it.

Without `ctxflow.source_hash` every retrieved item shows C6 as `unknown` with reason `no_item_hash` ("needs `ctxflow.source_hash` in the document metadata, or an index observer that declares it"), even if the source observer runs. Two ways to provide it:

- the app puts it in the retriever span metadata, as above (the SDK ingestion extras of `ctxflow-otel` for LlamaIndex, Docling and Unstructured already stamp it in the chunk metadata when they parse the original file); or
- an index observer (`observe index`) declares it in its adapter, with `ctxflow.source_hash` in `c1:` mapped to the metadata of your index table (example in [Observers](#observer-index)). Then the app does not need to send it.

Using LangChain or LlamaIndex? With the OpenInference instrumentation (`openinference-instrumentation-langchain` or `-llama-index`, calling its `Instrumentor().instrument()` after `ctxflow_otel.init()`) these spans, with these attributes, are created for you. You only add the identity (`ctxflow_otel.conversation(...)`) and, for the catalog and C6, the `ctxflow.source_id`, `ctxflow.source_version` and `ctxflow.source_hash` keys in the document metadata.

## 4A. Topology A: SDK → collector → core

<a id="custody"></a>

> **Custody in topology A.** With the default (`CTXFLOW_CUSTODY=off` in the app, the default collector config) the text passes the collector to the core, and the SDK and the collector score usage (the SDK one first; the collector skips a trace already scored). For custody in your network, run the collector with the custody config (below) and set `CTXFLOW_CUSTODY=collector` **in the app**: the SDK leaves the text to **your own** collector, which removes it per dialect before the core (the SDK logs a warning as a reminder). Set it only when the app exports to your collector, in a private network, and prefer `collector` over `off` with the custody config (with `off` the collector still pseudonymizes every id and keeps no unkeyed hash, but without a key in the app it has to drop the source and chunk text hashes it cannot recompute). For custody in the app itself use `on`. Values: `off` (default), `on`, `collector`. Any other value is an error: `init()` raises `ValueError` and stops the app, while with `ctxflow-instrument` the app starts **without telemetry** and the error is only in its log, so look there if no data arrives. **Fail-closed:** with `collector`, if the app's exporter carries a ctxflow API key (`Bearer ctx_...` in `OTEL_EXPORTER_OTLP_HEADERS`) or points at a `*.ctxflow.sh` host, the SDK ignores `collector`, removes the text itself (mode `on`) and logs an error; any other public host only gets a warning (your collector may have a public name). With the worker route, the worker needs the text: with `on` it receives only lengths and hashes, evaluates nothing, and `used` and `assessed` stay at 0. The worker logs a warning (at most one every 5 minutes) when spans arrive without text, `/healthz` shows `content_stripped`, and for each such turn the worker emits a `ctxflow.usage` span with `ctxflow.usage.not_evaluated=no_text` (no text, no scores): the core counts those turns apart on the Usage signal (S7) and shows one line with a link here. They never count as assessed or used.

<a id="usage-collector"></a>

### Usage analytics for third-party instrumentation (collector)

If the app is instrumented by someone else's library (OpenInference for LangChain or LlamaIndex, OTel GenAI, OpenLLMetry) and does **not** run the ctxflow SDK, the collector scores usage (signal S7) for you. The `usage` processor of the gateway config groups the spans of each trace, takes the answer and the retrieved items out of the same attributes the SDK reads, computes the same score (`lexical-overlap-v1`, same threshold, same shared conformance vectors) and emits the `ctxflow.usage` span (ids, scores, flags). With the custody config the custody chain then removes the text, so the core never receives it. Nothing to install: the processor is in the image and in `make collector`, and both configs list it (the custody config before the custody chain).

- **Set in the app:** with the custody config, `CTXFLOW_CUSTODY=collector` if the app runs the ctxflow SDK for identity only (see the box above); with no SDK, nothing. Point the app's OTLP exporter at the collector (`http://collector:4318`). The app must send the text: if something strips it before the collector, the turn is reported as not evaluated (`no_text`), never as scored.
- **Skipped when the SDK already scored it:** a trace that carries a `ctxflow.usage` span is not scored again. Apps with the ctxflow SDK need nothing here.
- **Chunk ids:** with the default config they leave as stored (`usage.ids: plain`). With the custody config the collector replaces every document id by its HMAC under `CTXFLOW_HMAC_KEY` (the same value the SDK sends) in the spans and in the usage span; no raw id leaves it, and without a key no usage span is emitted.
- **Not created here:** the per-item ID and hash of the read side (`ctxflow.retrieval.item_ids`, `item_hashes`) come from the SDK. The custody config re-keys an `item_hashes` the SDK sent (recomputed from the item text still on the span), but never creates one, so third-party spans give usage (S7) but no hash join for the index.
- **When the score arrives:** after the root span ended and the trace was quiet for `settle` (8 s), or after `idle_timeout` (30 s) without a root (the turn is then marked incomplete). Memory is bounded (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); a trace evicted for size is never scored, and a turn that hit the per-trace limit is marked incomplete. Set `usage.enabled: false` in `config.gateway.yaml` to turn it off, or `usage.threshold` to change the cut (default 0.2).
- **Worker route:** `config.worker.yaml` turns `usage` off (the worker scores), so a trace is never scored twice.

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
docker pull ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0   # only for the worker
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

Alternative, without GHCR: build the images once from a checkout of this repository (the build runs Go inside Docker, you need no Go) and give them the same names, so the commands and the compose file work unchanged:

```sh
docker build -f collector/Dockerfile -t ghcr.io/oscarrollo/ctxflow-collector:0.2.0 .
docker build -f packages/worker/Dockerfile -t ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 .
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

<a id="usage"></a>

### Optional: run the edge worker next to the collector

The worker (`ctxflow-edge-worker usage`) scores, inside your network, whether the agent used the context items it retrieved. Its `ctxflow.usage` spans are signal **S7**: without it the core shows no "used" figures and no `context_ignored` omissions. The collector sends it a copy of the traces **with text**; the worker emits only ids and scores (`ctxflow.usage`). With the custody config the text never goes to ctxflow: the collector sends the core the usual copy without text. This is optional: without the worker config the collector works as above.

Both run on one private network, with the worker **not published** (it receives raw prompts and documents and has no authentication). Save this as `docker-compose.yml` (it is `examples/compose/docker-compose.yml` of the repository, which also documents an optional `build:` for repository checkouts) and set `CTXFLOW_TAG` to use another image tag (default `0.2.0`):

```yaml
services:
  collector:
    image: ghcr.io/oscarrollo/ctxflow-collector:${CTXFLOW_TAG:-0.2.0}
    # Custody config: add --config=/etc/ctxflow/custody.yaml after config.yaml and set CTXFLOW_HMAC_KEY.
    command: [--config=/etc/ctxflow/config.yaml, --config=/etc/ctxflow/worker.yaml]
    environment:
      CTXFLOW_CORE_ENDPOINT: ${CTXFLOW_CORE_ENDPOINT:?set the core URL}
      CTXFLOW_API_KEY: ${CTXFLOW_API_KEY:?set the project key}
      # CTXFLOW_HMAC_KEY: ${CTXFLOW_HMAC_KEY:?set a key of at least 32 bytes}   # custody config only
      CTXFLOW_WORKER_ENDPOINT: http://worker:4319
    ports: ["127.0.0.1:4317:4317", "127.0.0.1:4318:4318", "127.0.0.1:13133:13133"]
    mem_limit: 512m
    depends_on: [worker]
  worker:
    image: ghcr.io/oscarrollo/ctxflow-edge-worker:${CTXFLOW_TAG:-0.2.0}
    command: ["usage"]
    environment:
      CTXFLOW_WORKER_USAGE_HOST: 0.0.0.0   # reachable inside the compose network only
      OTEL_EXPORTER_OTLP_ENDPOINT: http://collector:4318
    mem_limit: 512m                        # no `ports:` on purpose
```

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com CTXFLOW_API_KEY=API_KEY
docker compose up -d
```

The collector starts with a third config file (`--config=/etc/ctxflow/worker.yaml`). Apps send to `http://localhost:4318` (same host) or to the host name of the collector. The app must send the text: leave `CTXFLOW_CUSTODY` at `off` (default config) or set `collector` (custody config), never `on` (box above).

| Variable | Where | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_ENDPOINT` | collector | Where the content copy goes. Default `http://127.0.0.1:4319`; in compose `http://worker:4319`. Plain http: use loopback or a private network only. No key is sent |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | worker | Where the `ctxflow.usage` spans go: the collector. **Needed only if the collector is not at the default `http://localhost:4318`** (for example in compose or another host: `http://collector:4318`). The worker on the host network next to the collector needs nothing |
| `CTXFLOW_WORKER_USAGE_HOST`, `_PORT` | worker | Receiver address, default `127.0.0.1:4319`. Other worker settings: see the README |

Without Docker (binary): `./ctxflow-collector --config config.gateway.yaml --config config.worker.yaml` (custody config: add `--config custody.yaml` after the first file) and `ctxflow-edge-worker usage` on the same host.

**When does data appear?** The worker waits about 8 s of quiet (`CTXFLOW_WORKER_USAGE_SETTLE_S`) after the last span of a turn before it scores it, then the `ctxflow.usage` span goes through the collector and the core normalizer processes it: expect roughly 10 to 30 s after the agent ends before `used` and omissions show up. The turn itself (without usage) shows earlier. `curl` the worker `/healthz` from inside the network (`docker compose exec worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:4319/healthz').read().decode())"`): `spans_received` and `evaluated` grow, and `content_stripped` or `not_evaluated` greater than 0 means the SDK removed the text (`CTXFLOW_CUSTODY=on`).

If the worker is down or slow, the collector drops the text copies after a short retry (10 s) and logs it; spans to the core keep flowing unchanged.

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

<a id="observers"></a>

## Observers: index and source (optional)

Two optional processes of the edge worker watch **your** systems and tell the core when they change, so it can say whether the agent worked with stale context (C6) and whether a retrieved chunk was in the index at that moment (C4). They never send content, only ids, versions and hashes.

| Observer | Command | Watches | Unlocks in the core |
|---|---|---|---|
| **Source observer** (`S10`) | `ctxflow-edge-worker observe source` | A directory or S3 bucket of original documents | C6 source freshness (`stale_context` omissions). Needs level N2 (sha256 of the original) |
| **Index observer** (`S9`) | `ctxflow-edge-worker observe index` | A Postgres/pgvector table of chunks, through a view you review | C4 index validity; optionally declares `ctxflow.source_hash` for the items |

Each observer works at a **level**. The level decides what it can see and which views of the core need it: see [Observer levels](#observer-levels).

C6 needs both sides to know the hash: the source observer at N2 publishes the hash of each original, and each retrieved item carries its `ctxflow.source_hash` (section "Source identity" above). Each observer needs an **adapter**: a small YAML file that names a connection, never a credential. The adapters come from the ctxflow core (signed, applied without a restart) or from local files (below). The reference of every setting is in the README of the `ctxflow-edge-worker` package; everything you need to run them is here.

Both observers send their spans with the OTLP exporter, so give them `OTEL_EXPORTER_OTLP_ENDPOINT` (the collector, as for the usage worker). They keep a small SQLite state file (what they saw, and an outbox of events not yet delivered): put it on a volume. If it is lost, the observer takes a new baseline (`resync`), and C6/C4 for the time in between stay `unknown` or `ambiguous`. The image writes it to `/var/lib/ctxflow/observe-state.sqlite` by default (`CTXFLOW_WORKER_OBSERVE_STATE_PATH`); run **one state volume per observer process**.

<a id="observer-levels"></a>

### Observer levels: N1 and N2

Set `level:` in the adapter. At N1 an index observer cannot see a text change that keeps the same version, and a source observer cannot compare content, only versions. N2 costs a read of the content inside your network (the worker hashes it; only the hash leaves). N1 reads metadata only.

| | N1 | N2 |
|---|---|---|
| **Index observer** (`S9`) sees | chunk ids, `ctxflow.source_id` and `ctxflow.source_version` (C1), inserts, updates and deletes | N1 plus a hash of each chunk text (`text_hash`, computed by the database in the view; the text never leaves) |
| **Source observer** (`S10`) sees | version of each document (ETag, or modification time and size) | N1 plus the `sha256` of the original file (`source_hash`) |

What each view of the core needs:

| In the core | N1 | N2 |
|---|---|---|
| Index health: C1 coverage and adds/deletes per day | yes (index N1) | yes |
| Index health: ID stability | partial: compares version only | yes (index N2: re-ingestion of an unchanged text is detected) |
| Index health: lag source to index | deletions only (needs S9 history); inserts and updates are not measured | all changes, if the index declares `ctxflow.source_hash` (else `partial`, or `unavailable` if none can be measured) |
| Sources: last version, when it changed, deleted in source but still indexed | yes | yes |
| Sources: index up to date (needs S9) | live sources: `unknown`; deleted sources: yes (all chunks gone or not) | yes, if the index declares `ctxflow.source_hash` |
| C6 source freshness (`stale_context` omissions) | live sources: `unknown`; an observed deletion gives `stale` (`source_deleted`) | yes, with `ctxflow.source_hash` on the item (span or index) |
| C4 index validity | yes (S4 and S9) | yes |
| Never retrieved (S4 and S9) | yes | yes; `partial` if the retrieved ids or the S4 coverage (whole environment) are incomplete; `unavailable` with no live chunks or no retrieved id matching the index |

C6 can also be `ambiguous` when the polling window leaves the order of a change and a retrieval open, at either level.

Rule of thumb: run the **source observer at N2** (it unlocks C6 for live sources, the lag of changes and "index up to date"), and the index observer at N1 or N2 according to whether you need the ID stability check. In the core, the Signals page shows which signals arrive and what each one unlocks.

<a id="observer-compose"></a>

### Docker compose example

Save this next to the collector `docker-compose.yml` (section 4A) as `observers.yml`. Both services use the same image as the usage worker.

```yaml
services:
  observe-index:
    image: ghcr.io/oscarrollo/ctxflow-edge-worker:${CTXFLOW_TAG:-0.2.0}
    command: ["observe", "index"]
    restart: unless-stopped
    environment:
      OTEL_EXPORTER_OTLP_ENDPOINT: http://collector:4318      # spans go through the collector
      CTXFLOW_WORKER_OBSERVE_INTERVAL_S: "60"                 # seconds between polls
      # Adapters from the ctxflow core (signed). Local files: see "Local adapters" below.
      CTXFLOW_WORKER_OBSERVE_ADAPTERS: control
      CTXFLOW_CORE_ENDPOINT: ${CTXFLOW_CORE_ENDPOINT:?set the core URL}
      CTXFLOW_API_KEY: ${CTXFLOW_API_KEY:?set the environment API key}
      CTXFLOW_ADAPTER_PUBLIC_KEY: ${CTXFLOW_ADAPTER_PUBLIC_KEY:?set the adapter public key}
      # One DSN per connection name an adapter uses: connection `app` -> ..._DSN_APP.
      CTXFLOW_WORKER_OBSERVE_DSN_APP: postgresql://ctxflow_observe:${OBSERVE_DB_PASSWORD:?set it}@db.example.com:5432/app
    volumes:
      - observe-index-state:/var/lib/ctxflow
    mem_limit: 256m
    depends_on: [collector]
  observe-source:
    image: ghcr.io/oscarrollo/ctxflow-edge-worker:${CTXFLOW_TAG:-0.2.0}
    command: ["observe", "source"]
    restart: unless-stopped
    environment:
      OTEL_EXPORTER_OTLP_ENDPOINT: http://collector:4318
      CTXFLOW_WORKER_OBSERVE_INTERVAL_S: "60"
      CTXFLOW_WORKER_OBSERVE_ADAPTERS: control
      CTXFLOW_CORE_ENDPOINT: ${CTXFLOW_CORE_ENDPOINT:?set the core URL}
      CTXFLOW_API_KEY: ${CTXFLOW_API_KEY:?set the environment API key}
      CTXFLOW_ADAPTER_PUBLIC_KEY: ${CTXFLOW_ADAPTER_PUBLIC_KEY:?set the adapter public key}
      # One root per connection name: connection `policies` -> ..._SOURCE_POLICIES (a directory, or a bucket name).
      CTXFLOW_WORKER_OBSERVE_SOURCE_POLICIES: /data/policies
    volumes:
      - observe-source-state:/var/lib/ctxflow
      - ./policies:/data/policies:ro                          # your original documents, read-only
    mem_limit: 256m
    depends_on: [collector]
volumes:
  observe-index-state:
  observe-source-state:
```

```sh
export CTXFLOW_ADAPTER_PUBLIC_KEY=...   # see below
export OBSERVE_DB_PASSWORD=...          # password of the read-only role
docker compose -f docker-compose.yml -f observers.yml up -d
docker compose -f docker-compose.yml -f observers.yml logs -f observe-source   # JSON logs: "adapter applied", "source polled"
```

| Variable | Needed | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_OBSERVE_ADAPTERS` | no (default `dir`) | `control` takes the adapters from `GET <CTXFLOW_CORE_ENDPOINT>/v1/adapters`; `dir` reads local files |
| `CTXFLOW_CORE_ENDPOINT`, `CTXFLOW_API_KEY` | with `control` | The core URL and the environment API key (the same ones as the collector) |
| `CTXFLOW_ADAPTER_PUBLIC_KEY` | with `control` | Ed25519 public key that signs your adapters, pinned by the worker. Without it the worker exits with code 2. Put it in the environment as base64 of the 32 raw bytes: `openssl pkey -in adapter-signing.pem -pubout -outform DER \| tail -c 32 \| base64 -w0` (a PEM also works if the variable holds real line breaks) |
| `CTXFLOW_WORKER_OBSERVE_ADAPTERS_POLL_S` | no (`60`) | Seconds between polls of the core for adapters |
| `CTXFLOW_WORKER_OBSERVE_DSN_<CONNECTION>` | per `kind: index` connection | DSN of a role with `SELECT` on the **view** only |
| `CTXFLOW_WORKER_OBSERVE_SOURCE_<CONNECTION>` | per `kind: source` connection | Root of the source: a directory, or an S3 bucket name (credentials: standard `AWS_*` variables; `AWS_ENDPOINT_URL` for MinIO and similar) |
| `CTXFLOW_WORKER_OBSERVE_INTERVAL_S` | no (`60`) | Seconds between polls of your index or source |
| `CTXFLOW_WORKER_OBSERVE_STATE_PATH` | no | State file; the image default is on `/var/lib/ctxflow` |

With the adapters from the core, the worker applies a new or changed adapter at the next poll of the control plane, without a restart. A connection an adapter names but you did not configure (`..._DSN_*` or `..._SOURCE_*` missing) is rejected and logged.

<a id="observer-index"></a>

### Index observer: the view and the role

The worker reads a **view**, never the table. It is generated from the adapter, and you review and create it. For a LlamaIndex/pgvector table `data_kb_chunks` whose `metadata_` column holds the ctxflow keys, this adapter (at level N2, it also declares `ctxflow.source_hash`):

```yaml
kind: index
name: kb_chunks
version: "1"
connection: app            # DSN in CTXFLOW_WORKER_OBSERVE_DSN_APP
level: N2                  # N1 sees version and C1 changes; N2 also sees a text change with the same version
table: data_kb_chunks      # only used to generate the view
view: ctxflow_observe_kb_chunks
id_column: node_id
text_column: text          # N2: the database hashes it in the view; the text never leaves
version_from: {column: metadata_, path: [ctxflow.source_version]}
c1:
  ctxflow.source_id: {column: metadata_, path: [ctxflow.source_id]}
  ctxflow.source_version: {column: metadata_, path: [ctxflow.source_version]}
  ctxflow.source_hash: {column: metadata_, path: [ctxflow.source_hash]}
```

Print the SQL (it needs no database; it reads local adapter files, so keep a copy of the adapter in a folder even if you publish it through the core):

```sh
docker run --rm -v "$PWD/adapters:/adapters:ro" -e CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR=/adapters \
  ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 observe index --print-view --adapter kb_chunks
```

Review the output, run it as the table owner, and create the role. **Run it again after every change of the adapter's mapping** (a new column, for example): the script runs `DROP VIEW IF EXISTS` and then `CREATE VIEW` in one transaction (a failed `CREATE` keeps the old view), because PostgreSQL does not let `CREATE OR REPLACE VIEW` add, remove or rename columns. The drop has no `CASCADE` (if another object depends on the view, it fails and drops nothing) and it removes the grants of the old view, so run the `GRANT` again:

```sql
-- once
CREATE ROLE ctxflow_observe LOGIN PASSWORD '...';
-- after each (re)creation of the view
GRANT USAGE ON SCHEMA public TO ctxflow_observe;
GRANT SELECT ON "ctxflow_observe_kb_chunks" TO ctxflow_observe;   -- the view only, never the table
```

<a id="observer-source"></a>

### Source observer: the folder

`observe source` polls a directory (mounted read-only into the container, as above) or an S3 bucket and emits one `source.version` span per document published, changed or removed. Use **level N2**: the worker computes the sha256 of each original inside your network and only the hash leaves. At N1 (metadata only) C6 stays `unknown` (`source_level_n1`). Adapter for the folder of the example (connection `policies`):

```yaml
kind: source
name: policies
version: "1"
connection: policies       # root in CTXFLOW_WORKER_OBSERVE_SOURCE_POLICIES
backend: dir               # or: s3
level: N2
include: ["*.md", "*.pdf", "*.docx"]   # optional; default every document
id_without_suffix: true    # politicas/vacaciones.md -> politicas/vacaciones
```

`ctxflow.source_id` of a document is its path relative to the root (and `prefix`, if set), without the extension if `id_without_suffix: true`. It **must equal the `ctxflow.source_id` your index and retriever use**, or C6 cannot match the document with its chunks.

<a id="observer-local-adapters"></a>

### Local adapters (alternative to the control plane)

Instead of `control`, mount a folder with the adapter files (`*.yaml`, both kinds in the same folder: each observer loads only its own kind) and drop the four `control` variables:

```yaml
    environment:
      CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR: /etc/ctxflow/adapters   # `dir` is the default mode
      # ... DSN / SOURCE / OTEL variables as above
    volumes:
      - ./adapters:/etc/ctxflow/adapters:ro                        # mount the folder, not a single file
```

Local adapters are not signed. The observer checks the files at every poll (`CTXFLOW_WORKER_OBSERVE_INTERVAL_S`) and loads them again when a file is added, changed or removed (log line `adapters reloaded`); a change that does not validate is logged (`adapter reload failed`) and the previous adapters keep running. A changed scope (level, table, columns, mapping) starts a new baseline (`resync`). The worker image of this version is needed for the reload; older images need a restart (`docker compose restart observe-index observe-source`) after a change.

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
| On the Docker host, **user-defined network** (compose, `docker network create`) | `host.docker.internal` may not be reachable from there, for example because of the host firewall. Reliable alternatives: put the core in the same network and use its service name; or on Linux run the collector and the worker with `--network host` and set `CTXFLOW_CORE_ENDPOINT=http://localhost:3310` (with `--network host`, `-p` is ignored; the worker and the collector then reach each other on `localhost`) |

The collector health check (`curl localhost:13133`) only says the collector process is up. It stays green when the core is unreachable or rejects the key (the exporter drops the batch and the collector does not report it), and the collector image has no shell to run a probe. To test the core use `ctxflow-edge-worker check`: it sends the collector's own request (same URL and key) and exits `0` when the core answers and accepts the key, `1` with one line otherwise (`core unreachable ...`, `core rejected the API key (401) ...`). The compose example runs it as the healthcheck of the `worker` service, so `docker compose ps` shows `unhealthy` in both cases. Treat it as readiness (an alert, `depends_on: condition: service_healthy`), not liveness: restarting the worker does not fix a wrong key or an unreachable core. It also fails when the endpoint answers something that is not the ctxflow core (a proxy page, for example). Without compose:

```sh
docker run --rm -e CTXFLOW_CORE_ENDPOINT -e CTXFLOW_API_KEY ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 check
```

The check sends a `text/plain` body on purpose: a good key gets `415` and nothing is ingested or marked as used. A rejected key also shows in the core: the key list says "Rejected 2 min ago", and the environment waiting screen too.

## 6. Check that it worked

Ingestion accepts an empty OTLP request with a valid key. This proves URL and key without the SDK:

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
| Collector log: `context deadline exceeded` when exporting | The collector cannot reach the core: wrong address or network (see "Networking"). The `13133` health check stays green; `ctxflow-edge-worker check` and the compose healthcheck fail |
| Collector log: `Permanent error` / `401` when exporting, or `ctxflow-edge-worker check` prints `rejected the API key (401)` | Revoked or wrong key in `CTXFLOW_API_KEY`. The core key list shows "Rejected ... revoked" or "wrong secret"; a key the core does not know leaves no trace there |
| Worker `/healthz`: `not_evaluated` grows, `evaluated` stays 0, `content_stripped` > 0; the core shows "N turns not evaluated: no text" on the usage page; worker log warns "spans arrive without text" | The SDK removed the text (`CTXFLOW_CUSTODY=on`): leave the default `off`, or set `collector` with the custody config (box in section 4A) |
| Turn visible, but no `used` and no omissions after a minute | Same as above, or the worker is not receiving: check `spans_received` in `/healthz` and `CTXFLOW_WORKER_ENDPOINT` in the collector |
| No spans after the script ends | Call `provider.shutdown()` (or `force_flush()`) before exit |

## Distribution

- **SDK**: `ctxflow-otel` 0.2.1 and `ctxflow-semconv` 0.2.0 are on TestPyPI (install line in section 2); PyPI follows the first partner feedback. Local wheels: `make build`.
- **Images**: `ghcr.io/oscarrollo/ctxflow-collector` and `ghcr.io/oscarrollo/ctxflow-edge-worker`, tags `0.2.0` and `0.2`, `linux/amd64` and `linux/arm64`. CI builds both images on every change (no push).
- **Collector binaries** (Linux and macOS, amd64 and arm64): pending.
