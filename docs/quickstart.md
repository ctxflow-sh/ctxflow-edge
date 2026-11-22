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

## 4A. Topology A: SDK → collector → core

### Run the collector

The collector reads three variables:

| Variable | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Core base URL, for example `https://core.example.com` (use https outside local tests, see section 5) |
| `CTXFLOW_API_KEY` | Project API key. Sent as `Authorization: Bearer <key>` |
| `CTXFLOW_HMAC_KEY` | Custody key, at least 32 bytes. The collector does not start without it. Create one with `openssl rand -hex 32` |

Ports: `4317` OTLP gRPC, `4318` OTLP HTTP, `13133` health check. The collector has no auth or TLS on these ports: run it in a private network.

**Docker image.** Release images will be published (pending; see "Distribution"). Until then build it once from a checkout of this repository. The build runs Go inside Docker, so you need no Go on your machine:

```sh
docker build -f collector/Dockerfile -t ctxflow-collector .
docker run -d --name ctxflow-collector --memory 512m \
  -p 4317:4317 -p 4318:4318 -p 13133:13133 \
  -e CTXFLOW_CORE_ENDPOINT=https://core.example.com \
  -e CTXFLOW_API_KEY=API_KEY \
  -e CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)" \
  ctxflow-collector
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

Both run on one private network, with the worker **not published** (it receives raw prompts and documents and has no authentication). From a checkout of this repository:

```sh
export CTXFLOW_CORE_ENDPOINT=https://core.example.com CTXFLOW_API_KEY=API_KEY
export CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"
docker compose -f examples/compose/docker-compose.yml up --build
```

`examples/compose/docker-compose.yml` starts the collector with a third config file (`--config=/etc/ctxflow/worker.yaml`) and the worker image (`CTXFLOW_WORKER_USAGE_HOST=0.0.0.0` inside the network, no `ports:`). Apps still send to `http://localhost:4318`.

| Variable | Where | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_ENDPOINT` | collector | Where the content copy goes. Default `http://127.0.0.1:4319`; in compose `http://worker:4319`. Plain http: use loopback or a private network only. No key is sent |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | worker | The collector (`http://collector:4318`): the `ctxflow.usage` spans go back through it to the core |
| `CTXFLOW_WORKER_USAGE_HOST`, `_PORT` | worker | Receiver address, default `127.0.0.1:4319`. Other worker settings: see the README |

Without Docker (binary): `./ctxflow-collector --config config.gateway.yaml --config custody.yaml --config config.worker.yaml` and `ctxflow-edge-worker usage` on the same host.

If the worker is down or slow, the collector drops the text copies after a short retry (10 s) and logs it; spans to the core keep flowing unchanged.

### Run the agent

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318   # the collector; the SDK adds /v1/traces
python agent.py
```

No API key in the app: the collector adds it. Optional: `CTXFLOW_HMAC_KEY` in the app (use the same value as the collector) gives equal HMACs from both layers.

## 4B. Topology B: SDK → core directly

No collector. The key is in the app environment, as an OTLP header (spaces are URL-encoded as `%20`):

```sh
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=https://core.example.com
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20API_KEY"
export CTXFLOW_HMAC_KEY="$(openssl rand -hex 32)"   # optional: keyed hash of each content value
python agent.py
```

Leave `CTXFLOW_CUSTODY` at its default (`on`): the SDK is the only place where content is removed. In topology A you can set `CTXFLOW_CUSTODY=off` in the SDK only if you trust the collector alone.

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
| No spans after the script ends | Call `provider.shutdown()` (or `force_flush()`) before exit |

## Distribution

- **SDK**: `ctxflow-otel` and `ctxflow-semconv` are built as wheels (`make build`). Publishing to TestPyPI and then PyPI is pending.
- **Collector**: CI builds the Docker image on every change (no push). Publishing release binaries (Linux and macOS, amd64 and arm64) and a versioned image to a registry is pending; this guide will point to them when they exist.
