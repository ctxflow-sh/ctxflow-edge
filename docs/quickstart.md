# ctxflow quickstart

From zero to a first trace in ctxflow-core. You do not need a checkout of this repository, only Python 3.10+ (3.12 recommended) and, for the collector, Docker or the release binary.

You need two values from ctxflow-core (see the core onboarding guide): the **core URL** (for example `https://core.example.com`) and a **project API key**. The examples call them `CORE_URL` and `API_KEY`.

## 1. Choose a topology

| | A. SDK → collector → core (recommended) | B. SDK → core directly |
|---|---|---|
| Where the SDK sends | `http://<collector-host>:4318` (no key in the app) | `CORE_URL` (the key is in the app) |
| API key lives in | the collector only | every app that exports |
| Content custody | SDK **and** collector (two layers) | the SDK only |
| Extra process | one collector per network | none |

Both use the same SDK and the same agent code. Only the environment variables change. Without a valid key the core answers `401 Unauthorized`: this is expected, and the exporter only logs it.

## 2. Install the SDK

From PyPI (once published) or TestPyPI:

```sh
pip install ctxflow-otel
# TestPyPI: dependencies come from PyPI, so keep it as an extra index
pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ ctxflow-otel
```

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

provider = ctxflow_otel.init()  # identity + content custody, exporter from OTEL_* variables
tracer = trace.get_tracer("my-agent")


def fake_llm(prompt: str) -> str:
    with tracer.start_as_current_span("chat fake-model") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.prompt", prompt)  # content: only its length/HMAC is exported
        return "Hello!"


with ctxflow_otel.conversation("conv-1", user_id="u1", turn=0):
    fake_llm("Hi, who are you?")
provider.shutdown()  # flush before the process exits
```

`conversation(id, user_id=..., session_id=..., turn=...)` sets the identity on every span started inside it. Values must be non-empty, at most 256 characters; `turn` is an integer >= 0.

### Instrument retrieval, tools and the answer (RAG)

The minimal agent shows only a model call. To see which documents the agent retrieved, whether it used them, tool failures and tokens, the turn needs this shape: one trace per user turn, with a root span `agent.turn`, a retriever span, a tool span and a model span. `rag_agent.py` below is a complete example with a fake LLM (40 lines). It uses the public constants of `ctxflow_semconv` (imported as `sc`); there are no other helpers.

```python
import json

import ctxflow_otel
import ctxflow_semconv as sc
from opentelemetry import trace

provider = ctxflow_otel.init()
tracer = trace.get_tracer("my-rag-agent")
KB = [("kb/shipping", "v3", "Shipping takes 3 to 5 days."), ("kb/warranty", "v1", "Two years.")]


def answer(question: str) -> str:
    with tracer.start_as_current_span(sc.AGENT_TURN_SPAN) as turn:  # one trace = one turn
        turn.set_attribute("openinference.span.kind", "AGENT")
        with tracer.start_as_current_span(sc.RETRIEVAL_SPAN) as span:
            span.set_attribute("openinference.span.kind", "RETRIEVER")
            for i, (doc_id, version, text) in enumerate(KB):
                meta = json.dumps({sc.SOURCE_ID: doc_id, sc.SOURCE_VERSION: version})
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
        turn.set_attribute("output.value", reply)  # plain-text answer: the worker reads it
        return reply


with ctxflow_otel.conversation("conv-rag-1", user_id="u1", turn=0):
    answer("How long does shipping take?")
provider.shutdown()
```

What each part does:

- **Root `agent.turn`** (`openinference.span.kind=AGENT`): `output.value` is the plain-text answer. The worker compares it with the retrieved documents. Without it the turn is skipped.
- **Retriever span** (`retrieval`, kind `RETRIEVER`): `retrieval.documents.N.document.{id,content,score,metadata}`. `metadata` is a JSON string with `ctxflow.source_id` and `ctxflow.source_version`: they identify the source of each document in the core catalog. `content` (the text) only reaches the worker, never the core.
- **Tool span** (`execute_tool <name>`, kind `TOOL`, `tool.name`): the failure is the **span status ERROR**. An exception that leaves the `with tracer.start_as_current_span(...)` block sets it for you; otherwise call `span.set_status(StatusCode.ERROR)`. `ctxflow.tool.status` (`OK` or `ERROR`) is **optional**: the core reads it first if present, and falls back to the span status. You do not need it.
- **Tokens and model**: on the model span set `gen_ai.operation.name` (`chat`, `text_completion` or `generate_content`), `gen_ai.request.model` (or `gen_ai.response.model`) and `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens`. The core recognizes a model call by `gen_ai.operation.name`; without it the usage attributes are ignored and the turn shows tokens and model as "n/a".

Using LangChain or LlamaIndex? With the OpenInference instrumentation (`openinference-instrumentation-langchain` or `-llama-index`, calling its `Instrumentor().instrument()` after `ctxflow_otel.init()`) these spans, with these attributes, are created for you. You only add the identity (`ctxflow_otel.conversation(...)`) and, for the catalog, the `ctxflow.source_id` and `ctxflow.source_version` keys in the document metadata.

## 4A. Topology A: SDK → collector → core

> **Usage analytics needs the text to reach the worker.** With the worker route, set `CTXFLOW_CUSTODY=off` **in the app**. By default the SDK removes the text before it leaves the process (safe default), so the worker receives only lengths and hashes, evaluates nothing, and `used` and `assessed` stay at 0 (the worker only logs a warning). With custody off in the SDK, the collector removes the text before the core: the core never receives it. Set it only when the app exports to **your own** collector, in a private network. The worker warns once if spans arrive without text, and `/healthz` shows `content_stripped`.

### Run the collector

The collector reads three variables:

| Variable | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Core base URL, for example `https://core.example.com` (use https outside local tests, see section 5) |
| `CTXFLOW_API_KEY` | Project API key. Sent as `Authorization: Bearer <key>` |
| `CTXFLOW_HMAC_KEY` | Custody key, at least 32 bytes. The collector does not start without it. Create one with `openssl rand -hex 32` |

Ports: `4317` OTLP gRPC, `4318` OTLP HTTP, `13133` health check. The collector has no auth or TLS on these ports: run it in a private network.

**Docker image.** Release images will be published (pending; see "Distribution"). Until then build the images once from a checkout of this repository (the build runs Go inside Docker, you need no Go). After that you do not need the checkout. Tag them as the compose file expects (`ctxflow-collector:latest`, `ctxflow-edge-worker:latest`):

```sh
docker build -f collector/Dockerfile -t ctxflow-collector:latest .
docker build -f packages/worker/Dockerfile -t ctxflow-edge-worker:latest .   # only for the worker
docker run -d --name ctxflow-collector --memory 512m \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -e CTXFLOW_CORE_ENDPOINT=https://core.example.com \
  -e CTXFLOW_API_KEY=API_KEY \
  -e CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)" \
  ctxflow-collector:latest
```

The image already holds both config files (`/etc/ctxflow/config.yaml` and `/etc/ctxflow/custody.yaml`). The image has no shell, so check that no variable is empty before `docker run`. `--memory` is needed: the memory limiter works on a percentage of the container limit.

**Release binary.** The release archive holds `ctxflow-collector`, `config.gateway.yaml` and `custody.yaml`. The collector merges two config files, so pass both:

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com
export CTXFLOW_API_KEY=API_KEY
export CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"
./ctxflow-collector --config config.gateway.yaml --config custody.yaml
```

(Source: `collector/config.gateway.yaml` and `collector/generated/custody.yaml` in the repository.) Check it is up (it takes a few seconds):

```sh
curl -s localhost:13133   # {"status":"Server available", ...}
```

### Optional: run the edge worker next to the collector

The worker (`ctxflow-edge-worker usage`) scores, inside your network, whether the agent used the context items it retrieved. The collector sends it a copy of the traces **with text**; the worker emits only ids and scores (`ctxflow.usage`), and the text never goes to ctxflow. The collector sends the core the usual copy without text. This is optional: without the worker config the collector works as above.

Both run on one private network, with the worker **not published** (it receives raw prompts and documents and has no authentication). Save this as `docker-compose.yml` (it is `examples/compose/docker-compose.yml` of the repository, which also documents an optional `build:` for repository checkouts) and set `CTXFLOW_TAG` if your images are not `latest`:

```yaml
services:
  collector:
    image: ctxflow-collector:${CTXFLOW_TAG:-latest}
    command: [--config=/etc/ctxflow/config.yaml, --config=/etc/ctxflow/custody.yaml, --config=/etc/ctxflow/worker.yaml]
    environment:
      CTXFLOW_CORE_ENDPOINT: ${CTXFLOW_CORE_ENDPOINT:?set the core URL}
      CTXFLOW_API_KEY: ${CTXFLOW_API_KEY:?set the project key}
      CTXFLOW_HMAC_KEY: ${CTXFLOW_HMAC_KEY:?set a key of at least 32 bytes}
      CTXFLOW_WORKER_ENDPOINT: http://worker:4319
    ports: ["127.0.0.1:4317:4317", "127.0.0.1:4318:4318", "127.0.0.1:13133:13133"]
    mem_limit: 512m
    depends_on: [worker]
  worker:
    image: ctxflow-edge-worker:${CTXFLOW_TAG:-latest}
    command: ["usage"]
    environment:
      CTXFLOW_WORKER_USAGE_HOST: 0.0.0.0   # reachable inside the compose network only
      OTEL_EXPORTER_OTLP_ENDPOINT: http://collector:4318
    mem_limit: 512m                        # no `ports:` on purpose
```

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com CTXFLOW_API_KEY=API_KEY
export CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"
docker compose up -d
```

The collector starts with a third config file (`--config=/etc/ctxflow/worker.yaml`). Apps send to `http://localhost:4318` (same host) or to the host name of the collector. Remember `CTXFLOW_CUSTODY=off` in the app (box above).

| Variable | Where | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_ENDPOINT` | collector | Where the content copy goes. Default `http://127.0.0.1:4319`; in compose `http://worker:4319`. Plain http: use loopback or a private network only. No key is sent |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | worker | Where the `ctxflow.usage` spans go: the collector. **Needed only if the collector is not at the default `http://localhost:4318`** (for example in compose or another host: `http://collector:4318`). The worker on the host network next to the collector needs nothing |
| `CTXFLOW_WORKER_USAGE_HOST`, `_PORT` | worker | Receiver address, default `127.0.0.1:4319`. Other worker settings: see the README |

Without Docker (binary): `./ctxflow-collector --config config.gateway.yaml --config custody.yaml --config config.worker.yaml` and `ctxflow-edge-worker usage` on the same host.

**When does data appear?** The worker waits about 8 s of quiet (`CTXFLOW_WORKER_USAGE_SETTLE_S`) after the last span of a turn before it scores it, then the `ctxflow.usage` span goes through the collector and the core normalizer processes it: expect roughly 10 to 30 s after the agent ends before `used` and omissions show up. The turn itself (without usage) shows earlier. `curl` the worker `/healthz` from inside the network (`docker compose exec worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:4319/healthz').read().decode())"`): `spans_received` and `evaluated` grow, and `content_stripped` greater than 0 means the SDK removed the text (custody on).

If the worker is down or slow, the collector drops the text copies after a short retry (10 s) and logs it; spans to the core keep flowing unchanged.

### Run the agent

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318   # the collector; the SDK adds /v1/traces
python agent.py   # or rag_agent.py
```

With the worker route, add `export CTXFLOW_CUSTODY=off` to the app (box above). No API key in the app: the collector adds it. Optional: `CTXFLOW_HMAC_KEY` in the app (use the same value as the collector) gives equal HMACs from both layers.

## 4B. Topology B: SDK → core directly

No collector. The key is in the app environment, as an OTLP header (spaces are URL-encoded as `%20`):

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=https://core.example.com
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20API_KEY"
export CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"   # optional: keyed hash of each content value
python agent.py
```

Leave `CTXFLOW_CUSTODY` at its default (`on`): the SDK is the only place where content is removed. In topology A with the worker you set `CTXFLOW_CUSTODY=off` on purpose (see the box in section 4A); without the worker, leave it on.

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
  ./ctxflow-collector --config config.gateway.yaml --config custody.yaml --config config.local.yaml
```

With Docker, mount the file and pass the three config paths (a core on your host is `host.docker.internal`; on Linux add `--add-host=host.docker.internal:host-gateway`):

```sh
docker run -d --name ctxflow-collector --memory 512m \
  --add-host=host.docker.internal:host-gateway \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -v "$PWD/config.local.yaml:/etc/ctxflow/config.local.yaml:ro" \
  -e CTXFLOW_CORE_ENDPOINT=https://host.docker.internal:3443 \
  -e CTXFLOW_API_KEY=API_KEY \
  -e CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)" \
  ctxflow-collector \
  --config=/etc/ctxflow/config.yaml --config=/etc/ctxflow/custody.yaml --config=/etc/ctxflow/config.local.yaml
```

### Networking: reach the core from the container

The collector in Docker must reach `CTXFLOW_CORE_ENDPOINT`. Pick the address by where the core runs:

| Core runs | Use |
|---|---|
| Public or company URL | `https://core.example.com`. Nothing else to do |
| On the Docker host, default bridge network | `http://host.docker.internal:3310` plus `--add-host=host.docker.internal:host-gateway` (needed on Linux) |
| On the Docker host, **user-defined network** (compose, `docker network create`) | `host.docker.internal` may not be reachable from there, for example because of the host firewall. Reliable alternatives: put the core in the same network and use its service name; or on Linux run the collector and the worker with `--network host` and set `CTXFLOW_CORE_ENDPOINT=http://localhost:3310` (with `--network host`, `-p` is ignored; the worker and the collector then reach each other on `localhost`) |

The collector health check (`curl localhost:13133`) only says the collector is up. It does **not** test the connection to the core: a wrong address shows only later, in the collector log, as `context deadline exceeded` (the exporter retries for a few seconds and then drops the batch). Check it with `docker logs ctxflow-collector`.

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
| Collector exits at start with an error about `hmac_key` | `CTXFLOW_HMAC_KEY` empty or shorter than 32 bytes |
| Collector log: `x509: certificate signed by unknown authority` | Self-signed core certificate; local only: use the override (section 5) |
| Collector log: `context deadline exceeded` when exporting | The collector cannot reach the core: wrong address or network (see "Networking"). The health check stays green |
| Worker `/healthz`: `skipped` grows, `evaluated` stays 0, `content_stripped` > 0; worker log warns "spans arrive without text" | The SDK removed the text: set `CTXFLOW_CUSTODY=off` in the app (box in section 4A) |
| Turn visible, but no `used` and no omissions after a minute | Same as above, or the worker is not receiving: check `spans_received` in `/healthz` and `CTXFLOW_WORKER_ENDPOINT` in the collector |
| No spans after the script ends | Call `provider.shutdown()` (or `force_flush()`) before exit |

## Distribution

- **SDK**: `ctxflow-otel` and `ctxflow-semconv` are built as wheels (`make build`). Publishing to TestPyPI and then PyPI is pending.
- **Collector**: CI builds the Docker image on every change (no push). Publishing release binaries (Linux and macOS, amd64 and arm64) and a versioned image to a registry is pending; this guide will point to them when they exist.
