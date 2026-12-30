<p align="center">
  <a href="https://ctxflow.sh">
    <img src=".github/assets/ctxflow-banner.png" alt="ctxflow.sh" width="720">
  </a>
</p>

<h3 align="center">Context observability for AI agents, end to end.</h3>

<p align="center">
  See what every agent retrieved, what it was given, what it did and whether its context was current,<br>
  from the source document to the answer. Built on OpenTelemetry.
</p>

<p align="center">
  <a href="https://pypi.org/project/ctxflow-otel/"><img src="https://img.shields.io/pypi/v/ctxflow-otel?label=ctxflow-otel&color=27D3E0" alt="PyPI"></a>
  <a href="https://www.npmjs.com/package/@ctxflow/otel"><img src="https://img.shields.io/npm/v/@ctxflow/otel?label=%40ctxflow%2Fotel&color=27D3E0" alt="npm"></a>
  <a href="https://packagist.org/packages/ctxflow/otel"><img src="https://img.shields.io/packagist/v/ctxflow/otel?label=ctxflow%2Fotel&color=27D3E0" alt="Packagist"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <a href="https://docs.ctxflow.sh"><img src="https://img.shields.io/badge/docs-docs.ctxflow.sh-27D3E0" alt="Documentation"></a>
</p>

<p align="center">
  <a href="https://ctxflow.sh"><b>Website</b></a> ·
  <a href="https://docs.ctxflow.sh"><b>Documentation</b></a> ·
  <a href="https://docs.ctxflow.sh/getting-started/quickstart/"><b>Quickstart</b></a> ·
  <a href="https://docs.ctxflow.sh/reference/changelogs/"><b>Changelog</b></a> ·
  <a href="https://app.ctxflow.sh"><b>Try the open beta</b></a>
</p>

---

## What is ctxflow?

ctxflow is an observability product for AI agents that work with retrieved context: RAG, tools and MCP servers. Your code sends OpenTelemetry traces; ctxflow shows two faces of it. For agents, conversations hold turns. For data processing (ingestion, ETL, enrichment), pipelines hold steps. Artifacts, such as a document or a chunk, link the two: a step that wrote a chunk and a turn that retrieved it point to the same artifact. For each agent turn, ctxflow answers four questions:

- **Retrieved**: Every retrieval call with its chunks, their scores, their source document and its version.
- **Given**: The chunks each retrieval delivered to the model in the turn.
- **Did**: Every tool call, client and server side, with its user, its status and its failures.
- **Current**: Whether each chunk was still in the index, and whether its source document was still the published version, at the moment of the retrieval.

ctxflow never polls your vector database, buckets or folders: it observes the processes that write and read your index. A figure whose input never arrived is shown as *not measured*, never as a false zero.

## What is in this repository

Everything of ctxflow that runs in your environment. All of it is Apache-2.0.

| Component | What it does |
|---|---|
| **[`ctxflow-otel`](packages/otel)** (Python 3.11+) | OpenTelemetry distribution: conversation and pipeline identity, `pipeline`, `step` and `artifact`, retrieval identity and `selection` steps, ingestion spans (LlamaIndex, Docling, Unstructured) and MCP propagation (mcp 1.x and 2.x). |
| **[`langchain-ctxflow`](packages/langchain-ctxflow)** (Python 3.11+) | `CtxflowMiddleware` for LangChain's `create_agent`: agent, conversation and end user with one line, on top of `ctxflow-otel`. |
| **[`ctxflow-haystack`](packages/ctxflow-haystack)** (Python 3.11+) | `instrument_haystack()` for Haystack: agent turns, model calls, tool calls and retrieved documents with one line, on top of `ctxflow-otel`. |
| **[`@ctxflow/otel`](packages/otel-js)** (Node.js 22.15+) | The same SDK specification for Node.js and TypeScript. |
| **[`ctxflow/otel`](packages/otel-php)**, **[`ctxflow/otel-openai`](packages/otel-openai)**, **[`ctxflow/otel-llphant`](packages/otel-llphant)**, **[`ctxflow/otel-neuron`](packages/otel-neuron)**, **[`ctxflow/otel-prism`](packages/otel-prism)**, **[`ctxflow/otel-laravel-ai`](packages/otel-laravel-ai)** (PHP 8.2+; `otel-laravel-ai` 8.3+) | The same SDK specification for PHP, plus GenAI spans for openai-php, LLPhant, Neuron AI, Laravel Prism and the Laravel AI SDK, one package each. |
| **[`ctxflow-semconv`](packages/semconv)** | The `ctxflow.*` semantic conventions with the JSON Schema of span attributes and the `gated` and `baggage` key lists, generated from one registry. |
| **[Collector](collector)** (optional) | An OpenTelemetry Collector distribution built from upstream components. It keeps the API key in one place in your network. |

The frameworks tested end to end are listed in [Supported frameworks](#supported-frameworks).

## Quickstart

Point the SDK at ctxflow (or at your collector) and run your agent. No code changes:

```sh
# Python
pip install ctxflow-otel
OTEL_SERVICE_NAME=my-agent OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 \
  OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<collector token>" \
  ctxflow-instrument python agent.py

# Node.js
npm install @ctxflow/otel
OTEL_SERVICE_NAME=my-agent OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 \
  OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<collector token>" \
  node --import @ctxflow/otel/register agent.js
```

Or one line in your entrypoint:

```python
import ctxflow_otel

ctxflow_otel.init()
```

Then check the setup on the host: `ctxflow-otel check`. The full guide (API key, collector, retrieval, ingestion, PHP) is at **[docs.ctxflow.sh](https://docs.ctxflow.sh/getting-started/quickstart/)**.

**What is sent.** By default the text of prompts, answers, chunks, tool calls and errors is sent to ctxflow as it is, so the app can show what each step saw. If your data must not leave your network, a self-hosted deployment is available on request. See [What is sent](https://docs.ctxflow.sh/data-and-privacy/what-is-sent/).

## Standards, not lock-in

- **OpenTelemetry end to end.** OTLP/HTTP, standard `OTEL_*` variables, no proprietary protocol.
- **Keep your tracing stack.** Instrumentation that emits OpenInference, OTel GenAI or OpenLLMetry works as it is. The collector exports OTLP, so it can also send the same traces to any other OTLP backend.
- **No rewrite of your retrieval.** Zero code with the launcher, one line with `init()`, or processors only if you own the `TracerProvider`.

## Supported frameworks

Each of these has an end-to-end scenario in [`e2e/`](e2e): a real app of that framework, at the pinned version, runs against a model stub and sends its spans to a real ctxflow core, and the test checks what the core shows (conversation, turn, tool calls, model, tokens, status). ctxflow reads the same OpenTelemetry GenAI and OpenInference spans from other versions and libraries.

| Framework | Tested version | How it reaches ctxflow | Section |
|---|---|---|---|
| LlamaIndex | `llama-index-core` 0.14.26 | `ctxflow-otel[llamaindex]` (OpenInference) | [Python](packages/otel/README.md#llamaindex-agent-llm-and-tool-spans) |
| LangChain | `langchain` 1.6.0 | `langchain-ctxflow` or `ctxflow-otel[langchain]` (OpenInference 0.1.93) | [Middleware](packages/langchain-ctxflow/README.md), [Python](packages/otel/README.md#langchain-and-langgraph) |
| LangGraph | `langgraph` 1.3.3 | `ctxflow-otel[langchain]` (OpenInference 0.1.93) | [Python](packages/otel/README.md#langchain-and-langgraph) |
| Haystack | `haystack-ai` 3.6.0 | `ctxflow-haystack` | [Haystack](packages/ctxflow-haystack/README.md) |
| Pydantic AI | `pydantic-ai-slim` 2.81.0 | Its own spans (`Agent.instrument_all()`) | [Python](packages/otel/README.md#pydantic-ai) |
| Google ADK | `google-adk` 2.16.1 | Its own spans | [Python](packages/otel/README.md#google-adk) |
| OpenLLMetry (Python) | `traceloop-sdk` 0.64.1 | `opentelemetry-instrumentation-openai` 0.64.1 | [Python](packages/otel/README.md#openllmetry-and-langfuse) |
| Langfuse (Python) | `langfuse` 5.3.0 | Its OpenTelemetry spans, with the OpenAI drop-in | [Python](packages/otel/README.md#openllmetry-and-langfuse) |
| OpenLLMetry (Node.js) | `@traceloop/instrumentation-openai` 0.27.0 | The instrumentation package, after `init()` | [Node.js](packages/otel-js/README.md#wire-your-llm-library) |
| Vercel AI SDK 7 | `ai` 7.1.5 | `@ai-sdk/otel` | [Node.js](packages/otel-js/README.md#wire-your-llm-library) |
| Vercel AI SDK 6 | `ai` 6.0.347 | `experimental_telemetry` | [Node.js](packages/otel-js/README.md#wire-your-llm-library) |
| openai-php | `openai-php/client` 0.22.0 (0.19.2 is the minimum) | `ctxflow/otel-openai`, `OpenAiInstrumentation::factory()` | [PHP](packages/otel-openai/README.md) |
| LLPhant | `theodo-group/llphant` 1.10.12 | `ctxflow/otel-llphant`, `LlphantInstrumentation` builders | [PHP](packages/otel-llphant/README.md) |
| Neuron AI | `neuron-core/neuron-ai` 4.1.39 | `ctxflow/otel-neuron`, `NeuronInstrumentation::instrument($agent)` | [PHP](packages/otel-neuron/README.md) |
| Laravel Prism | `prism-php/prism` 0.104.0 (0.103.0 is the minimum) | `ctxflow/otel-prism` | [PHP](packages/otel-prism/README.md) |

The Python and Node.js MCP propagation (`ctxflow-otel[mcp]`, OpenInference MCP instrumentation) and the ingestion extras (LlamaIndex, Unstructured, Docling) are described in their own sections of the package pages.

## Token usage of streamed calls

A streamed OpenAI-compatible chat completion reports its token usage only when the request sets `stream_options={"include_usage": True}` (`'stream_options' => ['include_usage' => true]` in PHP, `stream_options: { include_usage: true }` in Node.js). The ctxflow SDKs never add it to a request, and ctxflow does not estimate usage: it shows the figures that the instrumentation puts on the span. Without it, ctxflow shows no tokens for those streamed calls (the figure is *not measured*, not zero). Calls that are not streamed are not affected. Some frameworks set the option themselves; for the tested versions:

| Library | Streamed usage |
|---|---|
| `openai` (Python, Node.js), `openai-php/client` | Not added: pass `stream_options` in the call. |
| LlamaIndex (`llama-index-llms-openai` 0.9.1) | Not added: `OpenAI(..., additional_kwargs={"stream_options": {"include_usage": True}})`. |
| LangChain and LangGraph (`langchain-openai` 1.8.10) | `ChatOpenAI` adds it by default only when it talks to the default OpenAI endpoint (no `base_url`, `OPENAI_API_BASE` or `OPENAI_BASE_URL`, and no `openai_proxy` or custom HTTP client). With another endpoint (an OpenAI-compatible server) set `ChatOpenAI(..., stream_usage=True)`. |
| Haystack (`OpenAIChatGenerator`, 3.6.0) | Added when you pass a `streaming_callback` (unless you set `stream_options` yourself). |
| Pydantic AI (`OpenAIChatModel`, 2.81.0) | Added to streamed requests. |
| Google ADK through LiteLLM (2.16.1) | Added to streamed requests. |
| OpenLLMetry (Python, `opentelemetry-instrumentation-openai` 0.64.1), Langfuse OpenAI drop-in (5.3.0) | Not added: pass `stream_options` in the call. Both read the usage from the last chunk. |
| OpenLLMetry (Node.js, `@traceloop/instrumentation-openai` 0.27.0) | Not read: the instrumentation does not read the usage of a streamed chat from the chunks, so `include_usage` does not give tokens. With the instrumentation option `enrichTokens: true` it sets an estimate it counts itself (a local tokenizer, not what the provider billed). |
| Vercel AI SDK 6 and 7 (`@ai-sdk/openai` chat models) | Added to streamed requests. |
| LLPhant, Laravel Prism | Streamed chats are not traced by ctxflow, so there is nothing to configure. |
| Neuron AI (OpenAI and Mistral providers) | Added by Neuron to streamed requests. |

---

## Start here

Customer? Go to **[docs.ctxflow.sh](https://docs.ctxflow.sh)** and its [quickstart](https://docs.ctxflow.sh/getting-started/quickstart/). It covers everything you need, no checkout required: install the SDK, instrument retrieval, tools and answers (RAG example), run the collector (binary or Docker, compose example included), networking, `ctxflow-otel check`, and troubleshooting. The deployment is the SDK in the agent and in the ingestion, plus an optional collector (third-party instrumentation). Content, ids and hashes leave as they are: ctxflow has no custody; if your data must not leave your network, use self-hosted ctxflow. The sections below are reference (collector, conventions, SDK); the last one, **Development**, is for contributors.

## Collector (reference)

The ctxflow OpenTelemetry Collector distribution (built from upstream components only; no own code, no fork; manifest `collector/builder-config.yaml`). How to run it: [Deploy the collector](https://docs.ctxflow.sh/collector/deploy/).

One config, `collector/config.gateway.yaml` (the Dockerfile `CMD`), and one optional overlay, `collector/config.tls.yaml`, for TLS on the receivers. Health check on `:13133` (no token needed).

- OTLP (gRPC `:4317`, HTTP `:4318`) → `memory_limiter` → `batch` → OTLP/HTTP to ctxflow-core. Both receivers require the shared token (`Authorization: Bearer <token>`). Text passes through, chunk ids leave as stored. The upstream `transform`, `attributes` and `filter` processors are built into the distribution for your own rules; the config does not use them.

The collector has no usage processor since 0.2.2: ctxflow no longer judges whether the answer used a chunk (the core states that a chunk was delivered to the model). A config that still lists `usage` under `processors` and in the pipeline is rejected by the collector ("unknown type: usage"): remove both.

| Env var | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Base URL of ctxflow-core (OTLP/HTTP), e.g. `https://core.example.com`. `https://` is mandatory outside dev (`tls.insecure: false`) |
| `CTXFLOW_API_KEY` | Project key, sent as `Authorization: Bearer <key>` |
| `CTXFLOW_COLLECTOR_TOKEN` | Shared secret between your apps and the collector. Both OTLP receivers (`:4317`, `:4318`) reject a request without `Authorization: Bearer <token>` (HTTP `401`, gRPC `Unauthenticated`). Choose a long random value, for example `openssl rand -hex 32` |
| `CTXFLOW_COLLECTOR_TLS_CERT_FILE`, `CTXFLOW_COLLECTOR_TLS_KEY_FILE` | Only with the TLS overlay: paths to the PEM certificate chain and private key, readable inside the container |

Operational notes:
- All variables the config reads must be non-empty. `make collector-run` checks this; the distroless image has no shell, so there you must check it yourself before `docker run`. The collector fails closed on the token: with `CTXFLOW_COLLECTOR_TOKEN` unset or empty it refuses to start (`no bearer token provided`), it never accepts unauthenticated traffic.
- The token is always required. Without TLS it crosses the network in clear text: when app traffic leaves a network you trust, enable TLS (below). Rotate the token by restarting the collector with the new value and updating the apps.
- Apps send the token with the standard variable. The space after `Bearer` is written `%20`, as the OpenTelemetry exporter specification requires for header values:

  ```sh
  OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 \
  OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"
  ```

- TLS (server side only, no client certificates): add the overlay as a second `--config` and mount the certificate and key. Apps then use `https://` endpoints and must trust the certificate (`OTEL_EXPORTER_OTLP_CERTIFICATE` for a private CA).

  ```sh
  docker run --rm -p 4317:4317 -p 4318:4318 -v "$PWD/certs:/certs:ro" \
    -e CTXFLOW_CORE_ENDPOINT -e CTXFLOW_API_KEY -e CTXFLOW_COLLECTOR_TOKEN \
    -e CTXFLOW_COLLECTOR_TLS_CERT_FILE=/certs/tls.crt -e CTXFLOW_COLLECTOR_TLS_KEY_FILE=/certs/tls.key \
    ghcr.io/ctxflow-sh/ctxflow-collector:<tag> \
    --config=/etc/ctxflow/config.yaml --config=/etc/ctxflow/config.tls.yaml
  ```

  The key file must be readable by the image user (non-root).
- The `:13133` health check only says the process is up, not that the core accepts the key: run `ctxflow-otel check` with the same `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` ([ctxflow-otel check](#ctxflow-otel-check)).
- Give the container a memory limit (`docker run --memory ...`): `memory_limiter` uses `limit_percentage`, which needs a limit to be meaningful.
- Collector version changes in three places together: every `gomod` line of `collector/builder-config.yaml`, `OCB_VERSION` in the `Makefile` and the `OCB_VERSION` ARG in `collector/Dockerfile`. The distribution version (`dist.version`, image tag) is separate and follows the release.

## Semantic conventions

The registry in `packages/semconv/registry/` (YAML, format in its `README.md`) is the only place where attribute keys, span names and enums are written. `tools/semconv_gen.py` generates from it:

| Output | Used by |
|---|---|
| `packages/semconv/src/ctxflow_semconv/_generated.py` | Python: `from ctxflow_semconv import SOURCE_ID, IdMode` |
| `packages/semconv/src/ctxflow_semconv/schema/ctxflow-attributes.schema.json` | Validation of a span's `attributes` (`ctxflow_semconv.attributes_schema()`); unknown `ctxflow.*` keys are errors |
| `packages/semconv/generated/ts/semconv.ts` | The core, copied at a fixed tag. `packages/semconv-js/` builds it as the npm package `@ctxflow/semconv` (`make pack-js` makes the tarball; `release.yml` publishes it from `v0.2.2`) |
| `packages/semconv/generated/php/Semconv.php` | PHP: one `final class Ctxflow\Semconv\Semconv` with the constants (an enum member is `<ENUM>_<MEMBER>`, for example `ID_MODE_DETERMINISTIC`) |

The registry defines the `ctxflow.*` attributes, their enums, the `gated` and `baggage` marks and the key lists that follow from them.

Change the YAML, run `make gen` and commit the registry and the outputs together. Never edit the outputs by hand. `make gen-check` fails if any output (Python, schema, TS or PHP) is stale, or if `packages/semconv-js/package.json` has another version than `ctxflow-semconv`.

What every ctxflow SDK does (config, resource, identity from baggage, export) is in [docs/sdk-spec.md](docs/sdk-spec.md). Its executable part is the set of vectors in `packages/semconv/src/ctxflow_semconv/conformance/`, generated from the Python SDK by `tools/vectors_gen.py` (`make gen`): `config.json` (environment to config or error) and `identity.json` (baggage to span attributes; `conversation()` arguments to baggage or error) next to the hash and chunk-id vectors. `tests/test_sdk_conformance.py` runs the first two against the Python SDK. The whole-SDK check (tier 2) is `conformance/`: language-neutral scenarios, a driver per language that exports to an OTLP/HTTP stub, and goldens of the normalized spans made by the Python driver (`make gen` writes them, `make gen-check` finds them stale; `python conformance/harness.py compare <driver>` diffs another driver, `make conformance-compare` does it for every `conformance/drivers/*/driver.json` and is the tier 3 job `conformance` of CI, together with `make test-js` (tier 1 of the JS SDK); `tests/test_conformance_scenarios.py`). The format, the driver protocol and the normalization are in section 7 of the spec.

## ctxflow-otel (Python)

Adds identity (from baggage) and the read-side item identity to the OpenTelemetry SDK. The text leaves: prompts, answers, chunk text, tool results and exceptions reach ctxflow as the app wrote them (no custody). Install the instrumentations you need (OpenInference, Traceloop...) yourself; ctxflow depends on none.

### Quickstart

The step-by-step guide with a copy-paste agent is the [quickstart](https://docs.ctxflow.sh/getting-started/quickstart/). Summary:

```sh
pip install ctxflow-otel         # or ctxflow-otel[mcp] to propagate identity through MCP (mcp 1.x and 2.x)
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # a ctxflow collector, or ctxflow-core's OTLP endpoint
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"   # the collector token, or the project key for the core
```

Pick one of three integration levels, from least to most control:

```sh
# 0 lines of code: opentelemetry-instrument with the ctxflow distro and configurator
OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>" \
  ctxflow-instrument python app.py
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

**Collector option.** Point the endpoint at the ctxflow collector (see [Collector](#collector-reference)). Its config passes the text through to the core.

- `ctxflow-instrument` is `opentelemetry-instrument` with `OTEL_PYTHON_DISTRO=ctxflow` and `OTEL_PYTHON_CONFIGURATOR=ctxflow`. It loads every installed `opentelemetry_instrumentor`. `init()` loads none, except MCP and the ingestion extras when their extras are installed (see below): call the other instrumentors yourself. Setting either variable to another value disables the ctxflow pipeline (a warning is logged). With bare `opentelemetry-instrument`, the first installed distro/configurator entry point wins, so select ctxflow explicitly.
- `init()` and `ctxflow-instrument` share one code path, `CtxflowConfigurator`, a subclass of the SDK's `_OTelSDKConfigurator` (private by name, but the extension point upstream documents for distros). It installs a `TracerProvider` (resource with `service.name` plus `telemetry.distro.name/version`), `IdentityProcessor`, and the exporter chosen by `OTEL_TRACES_EXPORTER` behind a `BatchSpanProcessor` over `ItemIdentityExporter`. If `ctxflow-instrument` already configured the SDK, `init()` adopts that provider (no second export) and warns if the config you pass differs.
- Defaults, written to `os.environ` (user values win): `OTEL_TRACES_EXPORTER=otlp_proto_http`, `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`, `OTEL_METRICS_EXPORTER=none`, `OTEL_LOGS_EXPORTER=none`. Only traces are shipped: a metrics or logs exporter set by you is left as it is. `OTEL_SDK_DISABLED=true` makes the configurator do nothing.
- `OTEL_CONFIG_FILE` is not supported (declarative configuration ignores the ctxflow processors). `init()` raises. With `ctxflow-instrument` the error is logged and the app runs without telemetry (fail closed).
- `attach(provider)` adds `IdentityProcessor` and an OTLP/HTTP exporter (from `OTEL_EXPORTER_OTLP_*`, whatever `OTEL_TRACES_EXPORTER` says) behind `ItemIdentityExporter`. If an SDK provider is already the global one, `init()` does the same with a warning; a non-SDK provider is an error. Propagators are left to `OTEL_PROPAGATORS` (default `tracecontext,baggage`).

Configuration comes from the standard `OTEL_*` variables (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, ...) and:

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_DETERMINISTIC_IDS` | `off` | Deterministic chunk ids in the ingestion extras |
| `CTXFLOW_SOURCE_VERSION` | unset | Default source version of ingested documents |

`IdentityProcessor` copies these baggage entries to every span at start. The baggage key is the span attribute key:

| Baggage key / attribute | Type |
|---|---|
| `ctxflow.conversation.id`, `ctxflow.end_user.id` | string |
| `ctxflow.pipeline.id`, `ctxflow.pipeline.name`, `ctxflow.pipeline.parent_id` | string |

`CTXFLOW_CUSTODY` and `CTXFLOW_HMAC_KEY` of pre-release builds are ignored, with one warning at startup (there is no custody; use self-hosting). `CTXFLOW_USAGE`, `CTXFLOW_USAGE_THRESHOLD` and `CTXFLOW_USAGE_RETRIEVAL_TOOLS` have no effect since 0.2.2 (the usage judgement was removed), with one warning at startup.

The values are copied whole. Trust boundary: identity comes from incoming baggage, so it is as trustworthy as the caller that sent it. Do not use it for authorization.

### Example and measured overhead

In the repository (not in the packages or images), `examples/agent-mcp/` has an agent and an MCP server at the 0-line and 2-line levels, `run_check.py` (identity and content, 8 scenarios: SDK alone, collector; stdio and HTTP) and `bench.py` (per-turn overhead). Per-turn overhead of `ctxflow_otel.init()` on a 9-span turn (5 turn spans and 4 spans of the mcp 2.x SDK) with a fake LLM (i7-12650H, Python 3.12, 600 turns per mode):

| metric | no OTel | ctxflow | delta |
|---|---|---|---|
| p50 | 0.463 ms | 1.114 ms | +0.651 ms (+140.7 %) |
| p95 | 0.913 ms | 1.918 ms | +1.005 ms (+110.1 %) |

Details, the check table and limits are in `examples/agent-mcp/RESULTS.md` (repository only).

### Identity and MCP

```python
from ctxflow_otel import conversation

with conversation("conv-42", end_user_id="u1"):  # also `async with`
    ...  # every span started here carries the conversation

with conversation("conv-42", end_user_id="u1", propagate=True):
    ...  # also in the baggage: MCP and HTTP calls carry it to the service they call
```

`conversation()` and `pipeline()` mark the active span and the spans started in their block; they open no span. The first mark wins: a span that already belongs to another conversation or pipeline keeps its own. A block that marks no span logs one warning per process. A turn (`agent_turn`, or `conversation(id, turn=...)`) and a step (`step(name)`, or `pipeline(id, step=...)`) each open a span, and without an active span they start a trace: two turns in a conversation are two traces that share `ctxflow.conversation.id`. Inside an active span (for example an HTTP request) the turn is its child. `conversation()` validates its values (non-empty, trimmed) and can be shared between concurrent tasks. By default the marks are process-local: this process's spans carry them and they reach the backend with the spans, which resolves them per trace. `propagate=True` also puts the conversation id and the end user in the baggage, so they travel to the services you call. The baggage travels in plain HTTP headers to every service the process calls, third parties too; the backend resolves the marks per trace from the spans, so downstream spans do not need them. Code outside a step or a turn is observed only through the active span: an exception in `conversation()` or `pipeline()` without a step is recorded on it, if there is one, and the `exception` event carries the id (`ctxflow.conversation.id`, or `ctxflow.pipeline.id` and the name for a pipeline run, which the backend counts as failed). See the package READMEs.

Install `ctxflow-otel[mcp]` to propagate trace context and baggage in MCP `params._meta` (stdio and streamable HTTP), with the MCP Python SDK 1.24 or later, 1.x or 2.x (`mcp>=1.24,<3`). `ctxflow-instrument` and `init()` enable it (`ctxflow_otel.mcp.instrument_mcp()`); `attach()` does not, so call `instrument_mcp()` yourself if you own the provider. Needs `baggage` in `OTEL_PROPAGATORS` (the default; the configurator warns otherwise). Trace context and baggage travel exactly once with either major version:

- **mcp 2.x** propagates trace context natively (`params._meta`, W3C `traceparent` through the global propagator) and creates its own spans: a client span `MCP send <method>` and a server span per request, parent and child. The server keeps the incoming context only as the span's parent, so the handler would lose the baggage (and with it the conversation identity). `instrument_mcp()` detects native propagation (`ctxflow_otel.mcp.native_propagation()`, by feature, not by version) and, instead of `openinference-instrumentation-mcp` (which would inject a second time), adds a small middleware, to every server connection, that attaches the incoming baggage. There is no import-order rule. Do not call `MCPInstrumentor().instrument()` yourself.
- **mcp 1.x** does not propagate: `openinference-instrumentation-mcp` does, and it creates no spans, so the server needs its own (see `examples/agent-mcp/`).

The notes about transports below are for mcp 1.x. With mcp 1.24-1.30 use `streamable_http_client`: the deprecated `streamablehttp_client` is not instrumented.

- With mcp 1.x and `init()`, call the MCP client transports as module attributes (`from mcp.client import stdio; stdio.stdio_client(...)`) or call `init()` before importing them: the instrumentation replaces the function in its module, so `from mcp.client.stdio import stdio_client` done earlier keeps the uninstrumented one and the client sends no context. The same goes for servers: FastMCP binds `stdio_server` when it is imported, so with `init()` import `mcp.server.fastmcp` after calling it. `ctxflow-instrument` has no such limit (it instruments before the app starts).
- Baggage, `ctxflow.end_user.id` included when you pass `propagate=True`, travels in `_meta` to every MCP server you call, third-party ones too. The default `conversation()` keeps it local: pass `propagate=True` only when the server needs it, and do not put in it what those servers must not see.
- Stdio servers get a minimal environment from the MCP SDK. `ctxflow_otel.mcp.child_env("my-server")` builds one that forwards `OTEL_*` and `CTXFLOW_*` (secrets included: only for trusted servers). The SDK closes the server's stdin, waits 2 s and then sends SIGTERM, so for stdio servers set `OTEL_EXPORTER_OTLP_TIMEOUT` below 2000 and a low `OTEL_BSP_SCHEDULE_DELAY` (`child_env` defaults to 1500 and 200) or the last spans are lost.

### Ingestion extras

`pip install ctxflow-otel[llamaindex]` adds the ingestion extra for LlamaIndex (`llama-index-core>=0.14,<0.15`; tested on 0.14.0 and 0.14.26). `init()` and `ctxflow-instrument` enable it (`ctxflow_otel.ingest.instrument_ingest()`; `attach()` does not, call it yourself). The shared helpers (C1 metadata, deterministic ids, `ingest.*` spans) are in `ctxflow_otel.ingest.common`.

- It uses the public instrumentation dispatcher of LlamaIndex (a span handler, no patching). The embedding spans (`ingest.embed`) find their scope by the names of LlamaIndex functions on the call stack (`embed_nodes`, `BaseEmbedding.__call__`), so they depend on those names: that is why the extra is pinned `<0.15`. Level 1 (`ctxflow_transformations`) is the explicit alternative for `arun` and `num_workers > 1`.
- Every node gets `ctxflow.source_id`, `source_version`, `source_hash`, `chunker_version` and `id_mode` (and `embed_model`) in its metadata, hidden from the embedding and LLM text. The source comes from the input documents: set `ctxflow.source_id`/`source_version`/`source_hash` in their metadata, or use `ctxflow_otel.ingest.llamaindex.load_documents(root, version)`, which hashes the original file. `source_hash` is the sha256 of the original bytes. Without them: `file_path` or the document id, `source_version()` / `CTXFLOW_SOURCE_VERSION`, and the sha256 of the text.
- `CTXFLOW_DETERMINISTIC_IDS=on` gives each node `uuid5("ctxflow", source id | version | chunker version | ordinal)`, so re-ingesting the same version keeps the ids. The ordinal is `<document id>:<position>` for stable document ids and, for random (uuid4) ones, `h:<sha256 of the text>:<k>:<position>`. The chunker version is `llamaindex-<kind>-<hash of the parser config>`, so any setting that moves chunk boundaries changes the ids. `source_id` and `load_documents` document ids keep the file extension (`a.md`, `a.txt`).
- Spans: `ingest.run`, `ingest.parse` (`load_documents`), `ingest.chunk`, `ingest.embed` and `ingest.upsert`, with ids, hashes and lengths only. `ingest.upsert` runs from the last transformation to the end of the run (vector store write and docstore update; only if the pipeline has a `vector_store`); a write made directly with `vector_store.add/async_add` outside a run emits its own `ingest.upsert` per source. `delete`, `adelete`, `delete_nodes` and `adelete_nodes` of a vector store emit `ingest.delete` with the chunk ids this process wrote (nothing is emitted for ids it did not write, filters or `clear`; see `packages/otel/README.md`). A transformation served from the `IngestionPipeline` cache emits no span.

`pip install ctxflow-otel[docling]` (`docling>=2.150,<3`) adds `ingest.parse` for `DocumentConverter.convert`/`convert_all` with the `source_hash` (sha256) of the original file, and gives `DoclingReader` documents (`llama-index-readers-docling`) the same C1 so the LlamaIndex extra stamps `DoclingNodeParser` chunks. See `packages/otel/README.md` for limits.

## Export in `ctxflow-otel`

`init()`, `ctxflow-instrument` and `attach()` wrap the exporter with `ctxflow_otel.export.ItemIdentityExporter`. Content leaves as it is, and so do the ids. A LangChain or LangGraph run that is an agent turn also gets its agent attributes, with its question and answer as plain text. A failed LangChain model call leaves without its output when that is empty (no text, no tool calls, no content). A retrieval span gets `ctxflow.retrieval.item_ids` (ids as stored), `item_hashes` (sha256 of the normalized text) and `item_verifiable`. Ingestion spans carry `ctxflow.chunks.ids` as stored and `ctxflow.chunks.text_hashes` (the same sha256). If the item identity cannot be added to a span, the span is exported as it is (an error is logged once).

ctxflow does not change what other exporters of the same provider receive. If your data must not leave your network, run ctxflow self-hosted.

<a id="ctxflow-otel-check"></a>

## `ctxflow-otel check`

A command of the SDK (`ctxflow-otel check`, or `python -m ctxflow_otel check`) that checks one host with the variables its app or collector uses. One line per check (`ok:`, `warn:` or `FAIL:`); exit code `0` if no check failed, `1` otherwise.

| Check | Reads | Fails when |
|---|---|---|
| Config | `CTXFLOW_*` (same rules as `init()`) | A value is invalid |
| Exporter | `OTEL_TRACES_EXPORTER`, `OTEL_EXPORTER_OTLP_[TRACES_]ENDPOINT`, `..._HEADERS`, `..._CERTIFICATE`, `..._CLIENT_CERTIFICATE`, `..._CLIENT_KEY` | The traces endpoint is unreachable, answers `401` or `403`, or redirects. Passes when it is the core and accepts the key, or when another endpoint (your collector) accepts an empty OTLP request (`2xx`). Another status is a warning. Another `OTEL_TRACES_EXPORTER` is a warning, not probed |
| Core | `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` (the collector's), only when set | The core is unreachable, answers `401` or `403`, redirects, or the endpoint is not the core |

The probe is the request an OTLP exporter sends (same URL and headers) with a `text/plain` body: the core checks the key before the content type, so a good key gets `415` with the core's OTLP error body (`{"code":3,...}`) and nothing is ingested. Redirects are never followed (the key must not reach another host) and fail the check. Each probe has a 10 s deadline in total (DNS and slow servers included). A `user:password@` in a URL is sent as Basic auth, as the exporter's HTTP client does, and is never printed. The output never shows header values, credentials or URL query strings: errors are fixed reasons (`connection refused`, `TLS certificate not trusted`, ...), and a malformed header entry is reported by its position or name only. Like the exporter, the probe honours `HTTP_PROXY` / `HTTPS_PROXY`: an HTTP (non-TLS) proxy sees the headers, the API key included, the same as with the exporter. Use it where the collector runs (the collector reports healthy while its exporter drops every batch with a `401`, and its image has no shell) and on each app host. When the probe targets a collector that requires the collector token, put the token in `OTEL_EXPORTER_OTLP_HEADERS` (`Authorization=Bearer <token>`, URL-encoded as the exporter reads it); without it the probe reports a `401` FAIL. Treat it as readiness (an alert), not liveness: a restart does not fix a key or the network.

## Development

Dev-only content: not needed to use ctxflow. Requires [uv](https://docs.astral.sh/uv/) >= 0.12. The TS and PHP quality gates also need Node 22+, Composer and PHP 8.3+, which `packages/otel-laravel-ai` needs; the other PHP packages also run on 8.2. Enable the `iconv` extension, a dependency of PHP-CS-Fixer needs it.

### Layout

| Path | Package | What it is |
|---|---|---|
| `packages/semconv/` | `ctxflow-semconv` | Single source of truth for the contracts (C1-C9), JSON Schema and key lists |
| `packages/otel/` | `ctxflow-otel` | OpenTelemetry distribution for Python |
| `packages/langchain-ctxflow/` | `langchain-ctxflow` | The ctxflow middleware for LangChain agents |
| `packages/otel-js/` | `@ctxflow/otel` | OpenTelemetry distribution for Node.js (`make test-js`, `make conformance-compare`; `examples/js`) |
| `packages/semconv-js/` | `@ctxflow/semconv` | npm package built from the generated TS constants (`package.json`, `tsconfig`; no sources of its own) |
| `packages/semconv/composer.json` | `ctxflow/semconv` | Composer package of the generated PHP constants (`generated/php/`; no sources of its own; `README.php.md` is its README on Packagist). The PHP SDK takes it through a path repository |
| `packages/otel-php/` | `ctxflow/otel` | OpenTelemetry distribution for PHP (own Composer project; see its README). `make check-php` and `make test-php` cover it |
| `packages/otel-{openai,llphant,neuron,prism}/` | `ctxflow/otel-*` | One Composer package per instrumented PHP library; each requires `ctxflow/otel` |

`tools/` holds dev-only scripts, not shipped in any package.

### Build the collector
`collector/` is the ctxflow OpenTelemetry Collector distribution, built with [OCB](https://opentelemetry.io/docs/collector/custom-collector/) from upstream core and contrib components only (no fork). Manifest: `collector/builder-config.yaml`, pinned to collector v0.165.0. Customers do not need this: run the image or the binary as in [Deploy the collector](https://docs.ctxflow.sh/collector/deploy/). Building from source requires Go.

```sh
make collector       # installs OCB into collector/bin and builds collector/build/ctxflow-collector
make collector-run   # runs the default config (text passes; needs CTXFLOW_CORE_ENDPOINT, CTXFLOW_API_KEY, CTXFLOW_COLLECTOR_TOKEN)
make collector-validate  # validates the default config
collector/smoke-test.sh [image]  # e2e: receiver token auth and TLS overlay against a built image (needs docker, curl, openssl)
docker build -f collector/Dockerfile -t ghcr.io/ctxflow-sh/ctxflow-collector:0.8.2-alpha.0 .   # optional, distroless
```

### Compatibility and releases

Tested on 2026-11-27 (Python 3.12 and 3.13) and, with wheels built from this repository version, on 2026-12-05 (Python 3.11): install of the built wheels in a clean `uv` venv, `ctxflow_semconv.SOURCE_ID` import, and `ctxflow_otel.init()`. The matrix checks the install, not the propagation: MCP propagation is checked by `examples/agent-mcp/run_check.py` (repository only). Every row had the `[mcp]` extra installed; versions are the ones the resolver picked, except the last row, which pins every minimum.

| Python | opentelemetry-sdk | opentelemetry-instrumentation | mcp | openinference-instrumentation-mcp | Result |
|---|---|---|---|---|---|
| 3.11 | 1.40.0 | 0.61b0 | 2.3.0 | 2.1.9 | pass |
| 3.11 | 1.46.1 | 0.67b1 | 2.3.0 | 2.1.9 | pass |
| 3.11 | 1.40.0 | 0.61b0 | 1.24.0 | 2.0.0 | pass (all minimums) |
| 3.12 | 1.40.0 | 0.61b0 | 2.3.0 | 2.1.8 | pass |
| 3.12 | 1.45.2 | 0.66b2 | 2.3.0 | 2.1.8 | pass |
| 3.13 | 1.40.0 | 0.61b0 | 2.3.0 | 2.1.8 | pass |
| 3.13 | 1.45.2 | 0.66b2 | 2.3.0 | 2.1.8 | pass |
| 3.13 | 1.40.0 | 0.61b0 | 1.24.0 | 2.0.0 | pass (all minimums) |

Ingestion extras, tested on 2026-11-22 (Python 3.12 and 3.13) the same way (built wheels, clean `uv` venv, `ctxflow_otel.init()`, then the `examples/ingest` scenario (repository only): v1, v1 again, v2, v3, in default and deterministic id mode, with the `ctxflow_semconv` and `ctxflow-otel` 0.2.0 wheels; `opentelemetry-sdk` 1.45.2, `opentelemetry-instrumentation` 0.66b2). The Python 3.11 rows were run on 2026-12-05 the same way, with wheels built from this repository version (the 0.2.0 wheels require Python 3.12) and `opentelemetry-sdk` 1.46.1, `opentelemetry-instrumentation` 0.67b1. Pass means: C1 (`source_id` and `source_version`) on 100 % of the chunks, 100 % of the re-ingested chunks keep their id in deterministic mode, no content in any span (content check) and no ingest span from another tracer.

| Extra | Python | Library versions | Result |
|---|---|---|---|
| `[llamaindex]` | 3.11 | llama-index-core 0.14.19 (minimum) | pass |
| `[llamaindex]` | 3.11 | llama-index-core 0.14.26 (latest) | pass |
| `[llamaindex]` | 3.12 | llama-index-core 0.14.0 (minimum) | pass |
| `[llamaindex]` | 3.12 | llama-index-core 0.14.26 (latest) | pass |
| `[llamaindex]` | 3.13 | llama-index-core 0.14.0 (minimum) | pass |
| `[llamaindex]` | 3.13 | llama-index-core 0.14.26 (latest) | pass |
| `[unstructured]` | 3.11 | unstructured 0.27.1 (minimum published), unstructured-ingest 1.12.0 (minimum) | pass |
| `[unstructured]` | 3.11 | unstructured 0.27.39, unstructured-ingest 1.12.11 (latest) | pass |
| `[unstructured]` | 3.12 | unstructured 0.27.1 (minimum published), unstructured-ingest 1.12.0 (minimum) | pass |
| `[unstructured]` | 3.12 | unstructured 0.27.37, unstructured-ingest 1.12.11 (latest) | pass |
| `[unstructured]` | 3.13 | unstructured 0.27.1 (minimum published), unstructured-ingest 1.12.0 (minimum) | pass |
| `[unstructured]` | 3.13 | unstructured 0.27.37, unstructured-ingest 1.12.11 (latest) | pass |
| `[docling]` | 3.11 | docling 2.156.0, llama-index-core 0.14.26, llama-index-readers-docling 0.6.0, llama-index-node-parser-docling 0.6.0 (latest) | pass |
| `[docling]` | 3.12 | docling 2.151.1, llama-index-core 0.14.26, llama-index-readers-docling 0.6.0, llama-index-node-parser-docling 0.6.0 (latest) | pass |

The `[unstructured]` rows use the Markdown path (`unstructured[md]`, `strategy=fast`, `by_title` 500/150) into a local directory; PDF and DOCX are not covered. Docling pulls torch, so it ran once on Python 3.12 and once on Python 3.11, with the latest versions only (`DoclingReader` and `DoclingNodeParser` through the LlamaIndex extra). `ctxflow-otel` requires `ctxflow-semconv>=0.8.2a0,<0.9`, and `langchain-ctxflow` requires `ctxflow-otel` of the same release line; all packages share one version, written by hand only in `VERSION` (repository root). `make gen` writes it into the manifests, the ranges between the packages, the collector build, the examples and the generated files (`SEMCONV_VERSION` in TS and PHP, schema `$id`, `content-keys.json`, goldens); `make gen-check` (CI) fails when a copy differs. To change it, edit `VERSION`, run `make gen lock` and commit the result.

Branches: `main` is what is released; `staging` is the integration branch. Open `fix/*` and `feature/*` pull requests against `staging`. On `staging`, `VERSION` holds the next version with `-dev` (`X.Y.Z-dev`), and every push to `staging` publishes a dev pre-release of every artifact (same workflow, after the CI jobs): `ctxflow-semconv`, `ctxflow-otel` and `langchain-ctxflow` `X.Y.ZaN` on PyPI (pin the version, for example `pip install langchain-ctxflow==X.Y.ZaN`; `--pre` also takes pre-releases of every dependency), `@ctxflow/semconv` and `@ctxflow/otel` `X.Y.Z-alpha.N` on npm under the dist-tag `dev` (`npm i @ctxflow/otel@dev`), `ctxflow/*` `X.Y.Z-alpha.N` on Packagist (stability `alpha`: the root `composer.json` needs `"minimum-stability": "alpha"` with `"prefer-stable": true`), and the collector image `X.Y.Z-alpha.N` and `dev` on GHCR. N is the run number of the workflow, written into the build (`make stamp`) and never committed. A release is a pull request `staging` > `main` that sets `VERSION` to the release, then the tag (below); `main` is then merged back into `staging`, which moves to the next `-dev` version. Details: [docs/release-checklist.md](docs/release-checklist.md).

Release: push a tag `vX.Y.Z` on `main`; `.github/workflows/release.yml` checks it against the versions and the CHANGELOG dates, pushes the collector image to GHCR, then publishes the wheels and sdists to PyPI with trusted publishing (OIDC): `ctxflow-semconv` from the environment `pypi`, then `ctxflow-otel` from `pypi-otel`, then `langchain-ctxflow` from `pypi-langchain`. From `v0.2.2` it also publishes `@ctxflow/semconv` and `@ctxflow/otel` to npm with trusted publishing and provenance (environment `npm`; provenance needs the repository to be public). The one-time setup, the steps, what to do when a job fails and the rollback are in [docs/release-checklist.md](docs/release-checklist.md). Optional rehearsal on TestPyPI:

```sh
make build                                  # wheels and sdists in dist/, then `twine check`
UV_PUBLISH_TOKEN=pypi-... make publish-test # uv publish to https://test.pypi.org/legacy/
# verify in a clean venv (deps come from PyPI, ctxflow from TestPyPI)
uv venv /tmp/v && uv pip install --python /tmp/v/bin/python --default-index https://test.pypi.org/simple/ --index https://pypi.org/simple/ --index-strategy unsafe-best-match ctxflow-otel==0.2.2
/tmp/v/bin/python -c "from ctxflow_semconv import SOURCE_ID"
```

A version can be uploaded only once per index: bump it before the next upload.


### Run locally

```sh
make install     # uv sync --all-packages, npm ci, composer install (root and the PHP packages)
make check       # lint + format check + mypy --strict + generated files up to date + TS and PHP gates
make check-js    # tsc --noEmit (strict) on the generated TS, ESLint (typescript-eslint strict), Prettier
make check-php   # PHPStan level max and PHP-CS-Fixer (PER-CS) on the generated PHP and on the PHP packages (+ composer validate --strict)
make test-php    # PHP SDK: tier 1 vectors and tier 2 (the PHP driver against the goldens)
make pack-js     # npm pack of @ctxflow/semconv and @ctxflow/otel into dist/
make fmt         # fix lint and format
make gen         # regenerate the semconv outputs from the registry
```

CI runs `make check` (with Node 22 and PHP 8.4) on Python 3.11, 3.12 and 3.13 on every push to `main` and on every pull request, plus the collector validation.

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

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Report vulnerabilities as described in [SECURITY.md](SECURITY.md), never in a public issue. Everyone who takes part follows the [Code of Conduct](https://github.com/ctxflow-sh/.github/blob/main/CODE_OF_CONDUCT.md).

## License

[Apache License 2.0](LICENSE).
