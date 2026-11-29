# ctxflow quickstart

From zero to a first trace in ctxflow-core. You do not need a checkout of this repository, only Python 3.12+ (or Node.js 22.15+, section 3J) and, for the collector, Docker or the release binary.

You need two values from ctxflow-core (see the core onboarding guide): the **core URL** (for example `https://core.example.com`) and a **project API key**. The examples call them `CORE_URL` and `API_KEY`.

## 1. Choose a topology

| | A. SDK → collector → core (recommended) | B. SDK → core directly |
|---|---|---|
| Where the SDK sends | `http://<collector-host>:4318` (no key in the app) | `CORE_URL` (the key is in the app) |
| API key lives in | the collector only | every app that exports |
| Extra process | one collector per network | none |

Both use the same SDK and the same agent code. Only the environment variables change.

**Text and ids.** The text leaves (ADR-016): prompts, answers, chunk text, tool results and exceptions reach the core as the app wrote them, so it can show where an answer comes from. Chunk ids, hashes and metadata leave as they are: ids as the vector store holds them, hashes as plain sha256. There is no custody and no key to set up. If your data must not leave your network, run ctxflow self-hosted. `CTXFLOW_CUSTODY` and `CTXFLOW_HMAC_KEY` of pre-release builds are ignored (the SDK logs one warning). Without a valid API key the core answers `401 Unauthorized`: this is expected, and the exporter only logs it.

## 2. Install the SDK

From PyPI:

```sh
pip install ctxflow-otel==0.2.1
```

`ctxflow-otel` 0.2.1 pulls `ctxflow-semconv` 0.2.x.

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
        span.set_attribute("gen_ai.prompt", prompt)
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
                digest = ctxflow_otel.source_hash(original)  # sha256 of the whole original
                keys = {sc.SOURCE_ID: doc_id, sc.SOURCE_VERSION: version, sc.SOURCE_HASH: digest}
                meta = json.dumps(keys)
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
- **Retriever span** (`retrieval`, kind `RETRIEVER`): `retrieval.documents.N.document.{id,content,score,metadata}`. `metadata` is a JSON string with `ctxflow.source_id`, `ctxflow.source_version` and `ctxflow.source_hash` (next section). `content` (the text) leaves as it is.
- **Tool span** (`execute_tool <name>`, kind `TOOL`, `tool.name`): the failure is the **span status ERROR**. An exception that leaves the `with tracer.start_as_current_span(...)` block sets it for you; otherwise call `span.set_status(StatusCode.ERROR)`. `ctxflow.tool.status` (`OK` or `ERROR`) is **optional**: the core reads it first if present, and falls back to the span status. You do not need it.
- **Tokens and model**: on the model span set `gen_ai.operation.name` (`chat`, `text_completion` or `generate_content`), `gen_ai.request.model` (or `gen_ai.response.model`) and `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens`. The core recognizes a model call by `gen_ai.operation.name`; without it the usage attributes are ignored and the turn shows tokens and model as "n/a".

<a id="usage-sdk"></a>

### Usage analytics in the SDK (signal S7)

When a turn ends (its local root span: no parent, or a parent in another process), the SDK compares the answer with the text of the items the turn retrieved and emits one `ctxflow.usage` span with **ids and scores only**. The text is read in your process. Nothing else to install: it works with `init()`, `attach()` and `ctxflow-instrument`.

- **Method**: `lexical-overlap-v1`: the share of the answer's word 3-grams (lowercase, no accents) that also occur in the item. An item counts as used at a score of 0.2 or more. Items without text are not scored and the turn is marked incomplete.
- **Where the items come from**: retriever spans with OpenInference (`retrieval.documents.N.document.*`) or OTel GenAI (`gen_ai.retrieval.documents`) attributes, from your own code or an instrumentation in the same process. The answer is the plain-text `output.value` of the root span, or the output of the last model span (OpenInference, OTel GenAI or OpenLLMetry). For retrieval in **another process** (an MCP server), the agent scores the **result of the retrieval tool**: mark that tool span with `ctxflow.retrieval.tool=true` (or list the tool name in `CTXFLOW_USAGE_RETRIEVAL_TOOLS`), and make the result JSON with a list of `{id, text}` objects (also under `documents`, `results`, `items` or `chunks`, or inside the text of an MCP `CallToolResult`). Only entries with an id **and** a text count. The result of any other tool is never read: an order list is not retrieved context.
- **Settings**: `CTXFLOW_USAGE=off` disables it (default `on`). The usage span carries the chunk ids as stored. `CTXFLOW_USAGE_RETRIEVAL_TOOLS` lists retrieval tool names (comma separated). `CTXFLOW_USAGE_THRESHOLD` sets the score, above 0 and up to 1, from which an item counts as used (default `0.2`). If the SDK already scored a trace, the collector's `usage` processor skips it (see [Usage analytics for third-party instrumentation](#usage-collector)).

Each retrieval span also gets, from the same moment, the identity of what the vector store returned: `ctxflow.retrieval.item_ids` (each chunk id as stored), `ctxflow.retrieval.item_hashes` (sha256 of the text after Unicode NFC and one space per whitespace run) and `ctxflow.retrieval.item_verifiable` (false for an item with neither id nor text). They are measured on the retriever span, so before any reranker, compressor or snippet step that runs after it. A retriever that wraps a compressor reports what it returns.

The ingestion extras give the write side the same identity: `ctxflow.chunks.ids` with `ctxflow.chunks.text_hashes` (same hash as `item_hashes`, over the chunk text as stored) on the chunk, embed and upsert spans, and `source_id`, `source_version` and `source_hash` on every document read, changed or not. Example: `examples/usage/ingest_and_read.py` (`ingest` and `read` steps).

A complete example with local and MCP retrieval: `examples/usage/rag_agent.py` (`python rag_agent.py local` or `mcp`).

<a id="source-hash"></a>

#### Source identity: `source_id`, `source_version` and `source_hash`

Each retrieved item has to say which document it comes from and which state of it:

| Key | Meaning |
|---|---|
| `ctxflow.source_id` | Stable id of the **original document** in its source system (for example its path relative to the document root) |
| `ctxflow.source_version` | Version in which the current content of the document first appeared (your own label; it identifies the item in the core catalog) |
| `ctxflow.source_hash` | Hash of the **original document as it was indexed**: `ctxflow_otel.source_hash(original_bytes)` (a string is its UTF-8 bytes). It is the plain sha256 (64 hex). The bytes are hashed as they are, with no normalization. It is the hash of the whole original file, not of the chunk text |

`source_hash` is what lets ctxflow tell whether the agent was working with stale context (contract C6). Hash the **original file bytes** with `ctxflow_otel.source_hash`, in the ingestion pipeline and anywhere you set it by hand: if you hash something else (the parsed text, the chunk), every item will look `stale · hash_mismatch`. The ingestion extras do it for you (`source_hash` on `ingest.parse`, `ingest.chunk`, `ingest.embed`, `ingest.upsert` and in the chunk metadata). **Stable ids.** Chunk ids (with `CTXFLOW_DETERMINISTIC_IDS=on`) and source ids stay the same across runs when the document has a filename or a document id (`CTXFLOW_SOURCE_ROOT`, `ctxflow.source_id`, `id_`); ids that would come from the text are derived from its sha256, so they follow the content. A document without an explicit version gets a label derived from its hash (`h:<12 hex>`): set `source_version()` or `CTXFLOW_SOURCE_VERSION` to version your documents. Set it **when you index** and keep it in the chunk metadata, so the retriever can return it.

Without `ctxflow.source_hash` every retrieved item shows C6 as `unknown` with reason `no_item_hash`. Put it in the retriever span metadata, as above: the SDK ingestion extras of `ctxflow-otel` for LlamaIndex, Docling and Unstructured already stamp it in the chunk metadata when they parse the original file.

Using LangChain or LlamaIndex? With the OpenInference instrumentation (`openinference-instrumentation-langchain` or `-llama-index`, calling its `Instrumentor().instrument()` after `ctxflow_otel.init()`) these spans, with these attributes, are created for you. You only add the identity (`ctxflow_otel.conversation(...)`) and, for the catalog and C6, the `ctxflow.source_id`, `ctxflow.source_version` and `ctxflow.source_hash` keys in the document metadata.

## 3J. JavaScript and TypeScript

The Node.js SDK `@ctxflow/otel` (Node 22.15+) does what the Python SDK does for configuration, identity, the resource and export. It does no usage scoring: the core computes usage from the text it receives. Until it is on npm, build the two tarballs in a checkout (`make pack-js` writes `dist/ctxflow-semconv-0.2.1.tgz` and `dist/ctxflow-otel-0.2.1.tgz`) and install both.

```sh
npm install ./ctxflow-semconv-0.2.1.tgz ./ctxflow-otel-0.2.1.tgz
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318      # topology A (collector); or the core URL with the key header (topology B)
node --import @ctxflow/otel/register agent.mjs                # no code to add
```

In the agent, group the calls in a conversation. Spans started inside, also after an `await`, carry the identity:

```js
import { conversation } from "@ctxflow/otel";

await conversation("conv-1", { userId: "u1", turn: 0 }, () => answer("How long does shipping take?"));
```

`init()` (from `@ctxflow/otel`) replaces `--import` when you prefer code; call `await sdk.shutdown()` before exit. LLM calls are traced by the instrumentation of your library, started after the SDK:

- **OpenInference** (`@arizeai/openinference-instrumentation-openai` and the others). In ES modules patch the class by hand with `manuallyInstrument(OpenAI)`. The turn is a span of kind `AGENT` or `CHAIN` around the calls, with the answer in `output.value`; retriever spans follow the attributes of section 3.
- **Vercel AI SDK.** With AI SDK 7 (tested), install `@ai-sdk/otel` and call `registerTelemetry(new OpenTelemetry())` once. With AI SDK 6 and older, pass `experimental_telemetry: { isEnabled: true }` to each call (not tested).
- **OpenLLMetry (Traceloop)** (not tested). Register the instrumentation packages (for example `@traceloop/instrumentation-openai`) with `registerInstrumentations` after the SDK starts; do not call `traceloop.initialize()`, which installs its own provider.

A complete app with a stub of the OpenAI API (no key needed): `examples/js` (`npm install`, then `npm start -w ctxflow-example-js` with the variables above). Details, limits and the turn limit of 2^53 - 1: `packages/otel-js/README.md`.

## 4A. Topology A: SDK → collector → core

<a id="usage-collector"></a>

### Usage analytics for third-party instrumentation (collector)

If the app is instrumented by someone else's library (OpenInference for LangChain or LlamaIndex, OTel GenAI, OpenLLMetry) and does **not** run the ctxflow SDK, the collector scores usage (signal S7) for you. The `usage` processor of the gateway config groups the spans of each trace, takes the answer and the retrieved items out of the same attributes the SDK reads, computes the same score (`lexical-overlap-v1`, same threshold, same shared conformance vectors) and emits the `ctxflow.usage` span (ids, scores, flags). Nothing to install: the processor is in the image and in `make collector`, and the config lists it.

- **Set in the app:** nothing if there is no SDK. Point the app's OTLP exporter at the collector (`http://collector:4318`). The app must send the text: a turn without text is not scored.
- **Skipped when the SDK already scored it:** a trace that carries a `ctxflow.usage` span is not scored again. Apps with the ctxflow SDK need nothing here.
- **Chunk ids:** they leave as stored.
- **Not created here:** the per-item ID and hash of the read side (`ctxflow.retrieval.item_ids`, `item_hashes`) come from the SDK. The collector never creates them, so third-party spans give usage (S7) but no hash join for the index.
- **When the score arrives:** after the root span ended and the trace was quiet for `settle` (8 s), or after `idle_timeout` (30 s) without a root (the turn is then marked incomplete). Memory is bounded (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); a trace evicted for size is never scored, and a turn that hit the per-trace limit is marked incomplete. Set `usage.enabled: false` in `config.gateway.yaml` to turn it off, or `usage.threshold` to change the cut (default 0.2).

### Run the collector

The collector has one config (`/etc/ctxflow/config.yaml`, `config.gateway.yaml` in the repository): it passes the text to the core. It reads these variables:

| Variable | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Core base URL, for example `https://core.example.com` (use https outside local tests, see section 5) |
| `CTXFLOW_API_KEY` | Project API key. Sent as `Authorization: Bearer <key>` |

Ports: `4317` OTLP gRPC, `4318` OTLP HTTP, `13133` health check. The collector has no auth or TLS on these ports: run it in a private network.

**Docker image.** The release images are on GHCR (`linux/amd64` and `linux/arm64`). Pin the version tag:

```sh
docker pull ghcr.io/ctxflow-sh/ctxflow-collector:0.2.1
docker run -d --name ctxflow-collector --memory 512m \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -e CTXFLOW_CORE_ENDPOINT=https://core.example.com \
  -e CTXFLOW_API_KEY=API_KEY \
  ghcr.io/ctxflow-sh/ctxflow-collector:0.2.1
```

Alternative, without GHCR: build the image once from a checkout of this repository (the build runs Go inside Docker, you need no Go) and give it the same name, so the commands and the compose file work unchanged:

```sh
docker build -f collector/Dockerfile -t ghcr.io/ctxflow-sh/ctxflow-collector:0.2.1 .
```

The image holds the config at `/etc/ctxflow/config.yaml`, loaded by default. The image has no shell, so check that no variable is empty before `docker run`. `--memory` is needed: the memory limiter works on a percentage of the container limit.

**Release binary.** The release archive holds `ctxflow-collector` and `config.gateway.yaml`:

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com
export CTXFLOW_API_KEY=API_KEY
./ctxflow-collector --config config.gateway.yaml
```

(Source: `collector/config.gateway.yaml` in the repository.) Check it is up (it takes a few seconds):

```sh
curl -s localhost:13133   # {"status":"Server available", ...}
```

### Docker compose

Save this as `docker-compose.yml` (it is `examples/compose/docker-compose.yml` of the repository, which also documents an optional `build:` for repository checkouts) and set `CTXFLOW_TAG` to use another image tag (default `0.2.1`):

```yaml
services:
  collector:
    image: ghcr.io/ctxflow-sh/ctxflow-collector:${CTXFLOW_TAG:-0.2.1}
    command: [--config=/etc/ctxflow/config.yaml]
    environment:
      CTXFLOW_CORE_ENDPOINT: ${CTXFLOW_CORE_ENDPOINT:?set the core URL}
      CTXFLOW_API_KEY: ${CTXFLOW_API_KEY:?set the project key}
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

No API key in the app: the collector adds it.

## 4B. Topology B: SDK → core directly

No collector. The key is in the app environment, as an OTLP header (spaces are URL-encoded as `%20`):

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=https://core.example.com
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20API_KEY"
python agent.py
```

The text goes to the core as the app wrote it.

<a id="upgrade-pre-release"></a>

### Upgrading from pre-release builds: where did the edge worker go?

Pre-release builds had an edge worker (`ctxflow-edge-worker`, image `ghcr.io/ctxflow-sh/ctxflow-edge-worker`). It is retired (ADR-013) and is not part of 0.2.0, nor are its three jobs:

- **Usage (`ctxflow-edge-worker usage`):** the SDK scores each turn in your process, and the collector's `usage` processor scores third-party instrumentation. Remove the `worker` service and the `--config=/etc/ctxflow/worker.yaml` argument (that file is no longer in the image: the collector does not start with it).
- **Observers (`observe index`, `observe source`) and signed adapters:** ctxflow no longer reads your database or your document store. The index is observed from what writes it: the ingestion extras of the SDK (`ingest.*` spans) and the vector store client spans of OpenInference and OpenLLMetry. Remove the observer services, their SQLite state volume, the view's read-only role and `CTXFLOW_ADAPTER_PUBLIC_KEY`.
- **Health check (`ctxflow-edge-worker check`):** now `ctxflow-otel check` in the SDK (section 6).

## 5. Local testing with a local core

- **Core on plain `http://` (for example `http://localhost:3000`)**: the base collector config works as is. Only set `CTXFLOW_CORE_ENDPOINT=http://localhost:3000`. In topology B the SDK also accepts `http://`. The API key travels in clear text: local only.
- **Core on `https://` with a self-signed certificate**: the collector refuses it, because the base config keeps `tls.insecure: false` (never weakened). Add the local override as a second config file. It turns certificate verification off for the exporter only. Local tests only.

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

With Docker, mount the file and pass the config paths (a core on your host is `host.docker.internal`; on Linux add `--add-host=host.docker.internal:host-gateway`):

```sh
docker run -d --name ctxflow-collector --memory 512m \
  --add-host=host.docker.internal:host-gateway \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -v "$PWD/config.local.yaml:/etc/ctxflow/config.local.yaml:ro" \
  -e CTXFLOW_CORE_ENDPOINT=https://host.docker.internal:3443 \
  -e CTXFLOW_API_KEY=API_KEY \
  ghcr.io/ctxflow-sh/ctxflow-collector:0.2.1 \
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
- **Exporter:** the OTLP/HTTP traces endpoint of the SDK (`OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, their `_HEADERS` and the TLS files `_CERTIFICATE`, `_CLIENT_CERTIFICATE`, `_CLIENT_KEY`). If it is the core (topology B), the core must accept the key. Another endpoint (your collector, topology A) must accept an empty OTLP request (`2xx`; it forwards nothing). `401`, `403`, a redirect or no answer fail; another status is a warning.
- **Core (where the collector runs):** with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` set, the core must answer and accept that key.
- **Identity:** when the core accepted the key (in either check above), `check` asks it which project and environment the key belongs to and when data last arrived there (`GET /v1/whoami`; it ingests nothing). Use it to see that the key is the one you meant (Development or Production) and that your data reaches it. A core without that endpoint gives a `warn:` line, never a failure.

```sh
# topology B, on the agent host
OTEL_EXPORTER_OTLP_ENDPOINT=https://core.example.com OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20API_KEY" ctxflow-otel check
# ok: config: usage on
# ok: exporter sends to the ctxflow core at https://core.example.com/v1/traces, key accepted
# ok: identity: key targets project "Support Bot", environment "Development", last event 3 min ago

# topology A: the collector's settings
CTXFLOW_CORE_ENDPOINT=https://core.example.com CTXFLOW_API_KEY=API_KEY ctxflow-otel check
```

The probe sends a `text/plain` body on purpose: the core checks the key first, so a good key gets `415` and nothing is ingested or marked as used; a bad one gets `401`. A rejected key also shows in the core: the key list says "Rejected 2 min ago", and the environment waiting screen too. It also fails when `CTXFLOW_CORE_ENDPOINT` answers something that is not the ctxflow core (a proxy page, for example). A redirect is never followed, so the key never reaches another host: it fails the check. Each request has a 10 s deadline in total, so a full check takes at most about 50 s when every endpoint hangs (a healthy core answers in well under a second). A `user:password@` in a URL is sent as Basic auth, as the exporter does, and never printed. The output never shows header values, credentials or URL query strings: errors are fixed reasons (`connection refused`, `TLS certificate not trusted`, ...), and a malformed header entry is reported by its position or name only. Like the exporter, the probe honours `HTTP_PROXY` / `HTTPS_PROXY`: an HTTP (non-TLS) proxy sees the headers, the API key included, the same as with the exporter.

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
| Collector log: `x509: certificate signed by unknown authority` | Self-signed core certificate; local only: use the override (section 5) |
| Collector log: `context deadline exceeded` when exporting | The collector cannot reach the core: wrong address or network (see "Networking"). The `13133` health check stays green; `ctxflow-otel check` with the collector's settings fails |
| Collector log: `Permanent error` / `401` when exporting, or `ctxflow-otel check` prints `CTXFLOW_CORE_ENDPOINT rejected the key (401)` | Revoked or wrong key in `CTXFLOW_API_KEY`. The core key list shows "Rejected ... revoked" or "wrong secret"; a key the core does not know leaves no trace there |
| No spans after the script ends | Call `provider.shutdown()` (or `force_flush()`) before exit |

## PHP

The PHP SDK (`ctxflow/otel`, in `packages/otel-php/`; not on Packagist yet) is the same thing with the same variables: it puts the conversation and the user on every span and exports them by OTLP/HTTP, batched, when the process ends (one request is one process). It needs PHP 8.2+ and Composer. The usage score and the read-side item identity are computed by the core, not by this SDK.

```sh
composer require ctxflow/otel
export OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector-host>:4318   # topology A (B: the core URL and the key header)
export OTEL_SERVICE_NAME=my-agent
```

Zero code: add `OTEL_PHP_AUTOLOAD_ENABLED=true` to the environment of the PHP process (php-fpm: `env[...]` in the pool or `clear_env = no`). Or one line, `Ctxflow::init()`. Save as `agent.php` (`examples/php/agent.php` in the repository):

```php
<?php
require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use OpenTelemetry\API\Globals;

use function Ctxflow\Otel\conversation;

Ctxflow::init();
$tracer = Globals::tracerProvider()->getTracer('my-agent');

conversation(function () use ($tracer): void {
    $span = $tracer->spanBuilder('chat fake-model')->startSpan();
    $span->setAttribute('gen_ai.operation.name', 'chat');
    $span->setAttribute('gen_ai.prompt', 'Hi, who are you?');
    $span->end();
}, 'conv-1', userId: 'u1', turn: 0);
// no shutdown call: the spans are flushed when the script ends
```

`conversation($block, $conversationId, $userId, $sessionId, $turn)` has the same rules as the Python helper (non-empty, trimmed values of at most 256 characters; `turn` from 0 to 2^63 - 1) and throws `InvalidArgumentException` on a bad value. `CTXFLOW_*` variables are validated when the SDK starts. More in the package README.

### OpenAI PHP

If the app calls OpenAI with [`openai-php/client`](https://github.com/openai-php/client) (0.19.2 or later), build the client through ctxflow and every chat completion and Responses API call gets a GenAI span (`chat <model>`, kind CLIENT): `gen_ai.request.model`, `gen_ai.response.model`, token usage (`gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`), `gen_ai.input.messages` and `gen_ai.output.messages` (text), and, on a failure, `error.type` and the error status. The library is optional: `ctxflow/otel` does not require it, so install it yourself (`composer require openai-php/client`).

```php
use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;

$client = OpenAiInstrumentation::factory()->withApiKey(getenv('OPENAI_API_KEY'))->make();
$client->chat()->create(['model' => 'gpt-4o-mini', 'messages' => [['role' => 'user', 'content' => 'Hi']]]);
```

`factory()` returns the library's own `OpenAI\Factory` (chain `withBaseUri()`, `withOrganization()` and the rest), already set to send through a traced PSR-18 client; pass your own client to `factory($http)`. For a factory you build yourself, use `OpenAiInstrumentation::instrument($factory)`: it sets the traced client and the stream handler (Guzzle and Symfony `Psr18Client` clients; with another client set your own `withStreamHandler()`). If you only give `OpenAiInstrumentation::httpClient()` to `withHttpClient()`, `createStreamed()` fails with the library's "you must provide an stream handler" error until you add one. Wrap the calls of one agent turn in `agentTurn($block, $agent)` inside `conversation()`: it makes an `invoke_agent <agent>` span (`gen_ai.operation.name=invoke_agent`, `gen_ai.agent.name`, current while the block runs, so the LLM spans nest under it), returns what the block returns, and on an exception records it (ERROR status, `error.type`) and rethrows it unchanged. The core makes the agent turn from that span; without it each LLM call is its own synthesized turn, with no agent and no error status. See `examples/php/openai/app.php`. No PHP extension is needed. Notes:

- The span is made at the HTTP layer, so it needs the app to build its client this way. Streamed calls (`createStreamed()`) work as before and are not traced.
- A call that the API refuses (HTTP 4xx or 5xx) leaves a span with the error status, `error.type` set to the API's error code (`error.code` of the body, for example `rate_limit_exceeded`, else its `error.type`, else the HTTP status code) and the message of the API. A call that fails before an answer (network error) records the exception and `error.type` is its class. The app always gets the library's own exception, unchanged.
- If the instrumentation itself fails (for example an unsupported version of the library), one warning goes to the OpenTelemetry log and the call goes on with no span; `factory()` and `instrument()` then return the plain factory. A response or request body that cannot be rewound (a non-seekable stream) gives a span without text and token usage, or no span for a request, and one warning.
- `ctxflow/otel` conflicts with `openai-php/client` below 0.19.2.

Run the example without an OpenAI key, against a local stub of the API:

```sh
composer install --working-dir=examples/php
php -S 127.0.0.1:8089 examples/php/openai/stub.php &
OPENAI_BASE_URI=http://127.0.0.1:8089/v1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
  OTEL_SERVICE_NAME=php-openai php examples/php/openai/app.php
```

### Laravel Prism

If the app calls LLMs with [Laravel Prism](https://github.com/prism-php/prism) (`prism-php/prism` 0.103.x), install ctxflow for Laravel/Prism, `ctxflow/otel-prism` (it requires `ctxflow/otel`), and call `Ctxflow::init()` once (for example in `AppServiceProvider::boot()`):

```sh
composer require ctxflow/otel-prism
```

That is all: Laravel's package discovery registers `CtxflowPrismServiceProvider`, and every `Prism::text()` and `Prism::structured()` call, with any Prism provider (OpenAI, Anthropic, Gemini and the others), gets GenAI spans (`chat <model>`, kind CLIENT), one per LLM call: `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model` and `gen_ai.response.id`, token usage (`gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`), `gen_ai.system_instructions`, `gen_ai.input.messages` and `gen_ai.output.messages` (text, tool calls), `gen_ai.response.finish_reasons`, and, on a failure, `error.type` and the error status. Only `ctxflow/otel-prism` needs `illuminate/support`; `ctxflow/otel` stays free of Laravel.

```php
use Prism\Prism\Facades\Prism;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

conversation(fn() => agentTurn(function (): void {
    $reply = Prism::text()->using('openai', 'gpt-4o-mini')->withPrompt('Hi')->asText();
}, 'support-bot'), 'conv-1', userId: 'u1', turn: 0);
```

Wrap the calls of one agent turn in `agentTurn($block, $agent)` inside `conversation()`, as in the OpenAI PHP section: the core makes the agent turn from its `invoke_agent` span (Prism has no agent concept of its own, so ctxflow does not make one; without `agentTurn()` each LLM call is its own synthesized turn). See `examples/php/prism/app.php`. No PHP extension is needed. Notes:

- Hook: Prism has no events or middleware for its calls, and its HTTP calls differ by provider. ctxflow decorates the one seam they all share: the `PrismManager` in the container makes each request's `Provider` (through `Application::extend()`), and the provider it returns reads model, messages, usage and errors from Prism's own request and response objects. The container then holds a `TracedPrismManager` (a `PrismManager` that forwards the methods of a subclass of yours) and the providers are `TracedProvider` objects that forward the properties and methods of the real provider; `instanceof OpenAI` and `method_exists()` on a provider see the decorator.
- Tool loops: Prism runs the whole loop inside one `asText()` call and its response has one step per LLM call. Each step becomes its own `chat` span with its model, response id, tokens, messages (the assistant message with the tool calls, then the tool results) and finish reason (`tool_calls`, then `stop`). The spans are siblings under the current span (the `invoke_agent` span of `agentTurn()`), made when the call ends: while Prism runs your tool code no ctxflow span is active, so what the tool traces (for example an `execute_tool` span) is a sibling of the `chat` spans and never a child of a CLIENT span, as in GenAI semconv. Prism gives no timing per step, so the wall time of the call is split equally between the steps. A call that fails leaves one `chat` span with the error; the steps that had succeeded before it are lost with the exception.
- Cached input: Prism reports its prompt tokens without cache reads and writes. `gen_ai.usage.input_tokens` adds them back (GenAI semconv says it includes cached tokens), and `gen_ai.usage.cache_read.input_tokens` and `gen_ai.usage.cache_write.input_tokens` carry them when the provider reports them. The core does not read the two cache attributes yet.
- Only `text()` and `structured()` are traced. Streams (`asStream()` and the adapters), embeddings, images, audio and moderation work as before and are not traced. `Prism::fake()` bypasses the container, so a faked test makes no spans.
- A call that the provider refuses (HTTP 4xx or 5xx) leaves a span with the error status, `error.type` set to the provider's error code (`error.code` of the body, else its `error.type`, else the HTTP status code) and the provider's message. Any other exception (a connection error, a Prism exception) is recorded and `error.type` is its class. The app always gets Prism's own exception, unchanged.
- `ctxflow/otel-prism` requires `prism-php/prism` `^0.103`: the decorator extends Prism's `Provider` class, so it is tied to the minor version it was tested with. If the hook cannot be set, one warning goes to the OpenTelemetry log and the app goes on untraced. An app that turned package discovery off for `ctxflow/otel-prism` calls `PrismInstrumentation::install($app)` from its own service provider's `register()`.
- In a long-running worker (Horizon, Octane) the spans are not flushed per request: they leave with the batch timing or when the worker exits.

Run the example without an OpenAI key, against the local stub of the OpenAI example (the script builds the smallest Laravel container itself, a real app does not):

```sh
composer install --working-dir=examples/php
php -S 127.0.0.1:8089 examples/php/openai/stub.php &
OPENAI_BASE_URI=http://127.0.0.1:8089/v1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
  OTEL_SERVICE_NAME=php-prism php examples/php/prism/app.php
```

### LLPhant

If the app uses [LLPhant](https://github.com/LLPhant/LLPhant) (`theodo-group/llphant`, 1.10.11 or later) with its OpenAI chat, make the chat from a ctxflow config and wrap its tools: each chat request gets the same GenAI span as in "OpenAI PHP" (`chat <model>`: model, tokens, input and output messages, `error.type`), and each tool call the model makes gets an `execute_tool <name>` span (`gen_ai.tool.name`, `gen_ai.tool.description`, `gen_ai.tool.call.arguments` as JSON, `gen_ai.tool.call.result`; on an exception, the error status and `error.type` = its class). The library is optional (`composer require theodo-group/llphant`).

```php
use Ctxflow\Otel\Instrumentation\LLPhant\LlphantInstrumentation;
use LLPhant\Chat\OpenAIChat;

$chat = new OpenAIChat(LlphantInstrumentation::openAiConfig(model: 'gpt-4o-mini')); // key and URL from OPENAI_API_KEY, OPENAI_BASE_URL
$chat->addTool(LlphantInstrumentation::tool($functionInfo));

conversation(fn() => agentTurn(fn() => $chat->generateText('How long is the warranty?'), 'support-bot'), 'conv-1', userId: 'u1', turn: 0);
```

`openAiConfig()` takes the arguments of `OpenAIConfig` (`apiKey`, `url`, `model`, `modelOptions`) and `timeout`. How it hooks: LLPhant lets the app inject the `openai-php/client` client (`OpenAIConfig::$client`), so the config carries a client that sends through the traced PSR-18 client of the OpenAI instrumentation; LLPhant's own HTTP error handling (`HttpException` on a non-2xx answer) is kept, and the trace sits under it, so the span of a refused call has the API's error code as `error.type`. LLPhant has no agent concept, so wrap the calls of a turn in `agentTurn()` as in the OpenAI section. Notes:

- Only the OpenAI chat is covered. LLPhant's Anthropic, Mistral, Gemini and Ollama chats, its embeddings and its vector stores are not traced. Streamed chats (`generateChatStream()`) work as before and are not traced; the tool calls of a streamed chat still get their span.
- The tool span has no `gen_ai.tool.call.id`: LLPhant does not pass it to the tool. The tool runs through LLPhant's own `callWithArguments()`, so argument coercion does not change. `$functionInfo->instance` of a traced tool (and `definition->instance` in `$chat->functionsCalled`) holds a wrapper, not your object: use `LlphantInstrumentation::instanceOf($functionInfo)` to get the object.
- LLPhant requires `openai-php/client` `^0.19.2`, so a project with LLPhant runs the library on 0.19.x. `ctxflow/otel` conflicts with `theodo-group/llphant` below 1.10.11 and from 2.0.
- A failure of the instrumentation (for example an unsupported version) logs one warning and the chat runs without a span.

Run the example without an OpenAI key, against a local stub of the API (it has its own `composer.json`, because of the `openai-php/client` pin):

```sh
composer install --working-dir=examples/php/llphant
php -S 127.0.0.1:8090 examples/php/llphant/stub.php &
OPENAI_BASE_URL=http://127.0.0.1:8090/v1 OPENAI_API_KEY=sk-stub OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
  OTEL_SERVICE_NAME=php-llphant php examples/php/llphant/app.php

### Neuron AI (PHP)

If the app uses [Neuron AI](https://github.com/neuron-core/neuron-ai) agents (`neuron-core/neuron-ai`, MIT, **4.x only**, any release from 4.0.0), call `NeuronInstrumentation::instrument()` once on each agent and every run gets spans: `invoke_agent <name>` for the run, `chat <model>` (kind CLIENT) for each model call and `execute_tool <tool>` for each tool call, nested as they happen. A chat span has `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model` and `gen_ai.response.id` (when the provider answer has them), token usage, `gen_ai.system_instructions`, `gen_ai.input.messages` (the conversation sent) and `gen_ai.output.messages` (text and tool calls, with the finish reason); a tool span has the name, the call id, `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result`. It works with every provider of Neuron (OpenAI, Anthropic, Gemini, Mistral, Ollama and the rest), because it reads Neuron's own messages and token usage, not the HTTP bodies. The library is optional: `ctxflow/otel` does not require it, so install it yourself (`composer require neuron-core/neuron-ai`).

```php
use Ctxflow\Otel\Instrumentation\Neuron\NeuronInstrumentation;
use NeuronAI\Chat\Messages\UserMessage;

$agent = NeuronInstrumentation::instrument(SupportAgent::make()->setThreadId($threadId), 'support-bot');
conversation(fn() => $agent->chat(new UserMessage($question)), 'conv-1', userId: 'u1', turn: 0);
```

`instrument($agent, $name)` subscribes one listener to the agent and returns the agent (`$name` is `gen_ai.agent.name`, default the short class name). Call it on the agent you build; a copy made with `for($threadId)` keeps the listener. The run makes its own `invoke_agent` span, so `agentTurn()` is **not** needed around `chat()`, `stream()` or `structured()`; if you wrap the run in `agentTurn()` anyway, that span is the turn and the run adds no second `invoke_agent` (the model and tool spans nest under it). The core makes the agent turn from the run span: agent, model and tokens (the sum of the model calls), and no context item, because a call that is only an LLM call has no retrieval documents. See `examples/php/neuron/app.php`. No PHP extension is needed. Notes:

- Hook: Neuron emits typed observability events (PSR-14, one dispatcher for each agent) and `Agent::subscribe()` is its public way to listen. It needs no patching and no `ext-opentelemetry`. A run that is interrupted (an approval) or resumed is one `invoke_agent` span for each segment.
- A failed model call leaves a `chat` span with the error status and `error.type`: the provider error code of the body (`error.code`, else `error.type`, else the HTTP status) for an HTTP error, else the class of the exception. The `invoke_agent` span gets the error status and the class of the exception. The app always gets Neuron's own exception, unchanged. The exception is not recorded as a span event (its trace and message carry the URL of the call).
- A tool that returns `ToolOutput::error()` has the error status (`error.type=tool_error`). A tool that throws (Neuron's default: no tool error handler) fails the run: its span gets the error status and, when the run ends, `error.type` is the class of the exception. If you set a tool error handler, Neuron turns the exception into a result: the span shows that text and no error status. The calls of a parallel batch (`parallelToolCalls()`) get `execute_tool` spans that overlap, as siblings under the run; they are not current while they run, so spans made inside a tool of the batch do not nest under it.
- The chat span reads the stored conversation of the agent (`getChatHistory()`) to show the whole input, one more read of its message store for each model call; an agent without a thread id shows only the new messages. The last message is the one the model got (Neuron 4.1 adds the `setContext()` context to the question of the turn); on a later model call of the same turn (after a tool call) that context is not shown, because Neuron does not expose it there. The correction messages of `structured()` are not shown: structured output makes no `chat` span yet. Image, audio, file and reasoning content are not copied. Streamed runs get the same spans, ended when the stream ends, with no `gen_ai.response.id` or model of the answer; while you iterate the stream, the `chat` and `invoke_agent` spans are current in your loop, and a stream you keep half-read keeps them attached until it ends or is destroyed.
- If the hook cannot be set (an unsupported version of the library) one warning goes to the OpenTelemetry log and the agent runs with no spans. `ctxflow/otel` conflicts with `neuron-core/neuron-ai` below 4.0 and from 5.0. Not supported: `inspector-apm/neuron-ai` and earlier majors (some of their releases had other licence terms). Instrumenting the same agent twice, or a copy of it, is safe: the first listener that sees a run makes its spans. The name given to the first `instrument()` wins for the copies made by `for()`. Two `stream()` generators of agents that you iterate interleaved nest under each other (each keeps its spans current while you hold it); finish one before you start the next.

Run the example without an OpenAI key, against a local stub of the API (an agent with a tool: two model calls and one tool call for each question):

```sh
composer install --working-dir=examples/php
php -S 127.0.0.1:8090 examples/php/neuron/stub.php &
OPENAI_BASE_URI=http://127.0.0.1:8090/v1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
  OTEL_SERVICE_NAME=php-neuron php examples/php/neuron/app.php
```

## Distribution

- **SDK**: `ctxflow-otel` 0.2.1 and `ctxflow-semconv` 0.2.1 on PyPI (install line in section 2). Local wheels: `make build`.
- **Image**: `ghcr.io/ctxflow-sh/ctxflow-collector`, tags `0.2.1` and `0.2`, `linux/amd64` and `linux/arm64`. CI builds it on every change (no push). There is no edge worker image (retired, see [Upgrading from pre-release builds](#upgrade-pre-release)).
- **Collector binaries** (Linux and macOS, amd64 and arm64): pending.
