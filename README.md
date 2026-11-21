# ctxflow-edge

Everything of ctxflow that runs in the customer's environment: semantic conventions, the OpenTelemetry distribution, the collector, the edge worker and deployment. Licensed under Apache-2.0.

## Layout

| Path | Package | What it is |
|---|---|---|
| `packages/semconv/` | `ctxflow-semconv` | Single source of truth for the contracts (C1-C7), JSON Schema and dialect maps |
| `packages/otel/` | `ctxflow-otel` | OpenTelemetry distribution for Python |
| `packages/worker/` | `ctxflow-edge-worker` | Edge worker: usage evaluator, observers, MCP gateway, connectors |

`tools/` holds dev-only scripts, not shipped in any package. `deploy/` (compose and Helm) are added with their milestones.

## Run locally

Requires [uv](https://docs.astral.sh/uv/) ≥ 0.12.

```sh
make install     # uv sync --all-packages
make check       # lint + format check + mypy --strict + generated files up to date
make fmt         # fix lint and format
make gen         # regenerate the semconv outputs from the registry
make validate-spike  # validate the ctxobs spike spans (Postgres in Docker) against the contracts
```

CI runs `make lint`, `make typecheck` and `make gen-check` on every push to `main` and on every pull request.

## Collector

`collector/` is the ctxflow OpenTelemetry Collector distribution, built with [OCB](https://opentelemetry.io/docs/collector/custom-collector/) from upstream core and contrib components only (no fork). Manifest: `collector/builder-config.yaml`, pinned to collector v0.165.0. Requires Go.

```sh
make collector       # installs OCB into collector/bin and builds collector/build/ctxflow-collector
make collector-run   # runs it with collector/config.gateway.yaml (fails if an env var is empty)
make collector-validate  # validates the gateway config
docker build -f collector/Dockerfile -t ctxflow-collector .   # optional, distroless
```

Gateway mode (`collector/config.gateway.yaml`): OTLP (gRPC `:4317`, HTTP `:4318`) → `memory_limiter` → `batch` → OTLP/HTTP to ctxflow-core. Health check on `:13133`. The custody processors (redaction, transform, attributes) are added in the marked slot by a later task.

| Env var | Meaning |
|---|---|
| `CTXFLOW_CORE_ENDPOINT` | Base URL of ctxflow-core (OTLP/HTTP), e.g. `https://core.example.com`. `https://` is mandatory outside dev (`tls.insecure: false`) |
| `CTXFLOW_API_KEY` | Project key, sent as `Authorization: Bearer <key>` |

Operational notes:
- Both variables must be non-empty. `make collector-run` checks this; the distroless image has no shell, so there you must check it yourself before `docker run`.
- Run the gateway in a private network only: the OTLP receivers have no auth or TLS yet.
- Give the container a memory limit (`docker run --memory ...`): `memory_limiter` uses `limit_percentage`, which needs a limit to be meaningful.
- Collector version changes in three places together: `collector/builder-config.yaml`, `OCB_VERSION` in the `Makefile` and the `OCB_VERSION` ARG in `collector/Dockerfile`.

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

Adds identity (from baggage) and custody (content never leaves the process) to the OpenTelemetry SDK. Install the instrumentations you need (OpenInference, Traceloop...) yourself; ctxflow depends on none. Three integration levels:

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

- `ctxflow-instrument` is `opentelemetry-instrument` with `OTEL_PYTHON_DISTRO=ctxflow` and `OTEL_PYTHON_CONFIGURATOR=ctxflow`. It loads every installed `opentelemetry_instrumentor`. `init()` loads none, except MCP when the `[mcp]` extra is installed (see below): call the other instrumentors yourself. Setting either variable to another value disables the custody (a warning is logged). With bare `opentelemetry-instrument`, the first installed distro/configurator entry point wins, so select ctxflow explicitly.
- `init()` and `ctxflow-instrument` share one code path, `CtxflowConfigurator`, a subclass of the SDK's `_OTelSDKConfigurator` (private by name, but the extension point upstream documents for distros). It installs a `TracerProvider` (resource with `service.name` plus `telemetry.distro.name/version`), `IdentityProcessor`, and the exporter chosen by `OTEL_TRACES_EXPORTER` behind a `BatchSpanProcessor` over the custody. If `ctxflow-instrument` already configured the SDK, `init()` adopts that provider (no second export) and warns if the config you pass differs.
- Defaults, written to `os.environ` (user values win): `OTEL_TRACES_EXPORTER=otlp_proto_http`, `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`, `OTEL_METRICS_EXPORTER=none`, `OTEL_LOGS_EXPORTER=none`. Only traces get custody: a metrics or logs exporter set by you is not redacted (a warning is logged). `OTEL_SDK_DISABLED=true` makes the configurator do nothing.
- `OTEL_CONFIG_FILE` is not supported (declarative configuration ignores the ctxflow processors). `init()` raises. With `ctxflow-instrument` the error is logged and the app runs without telemetry (fail closed).
- `attach(provider)` adds `IdentityProcessor` and an OTLP/HTTP exporter (from `OTEL_EXPORTER_OTLP_*`, whatever `OTEL_TRACES_EXPORTER` says) behind the custody. If an SDK provider is already the global one, `init()` does the same with a warning; a non-SDK provider is an error. Propagators are left to `OTEL_PROPAGATORS` (default `tracecontext,baggage`).

Configuration comes from the standard `OTEL_*` variables (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, ...) and:

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_CUSTODY` | `on` | Content custody on/off (see below) |
| `CTXFLOW_HMAC_KEY` | unset | Secret used to hash content under custody |

`IdentityProcessor` copies these baggage entries to every span at start. The baggage key is the span attribute key:

| Baggage key / attribute | Type |
|---|---|
| `session.id`, `gen_ai.conversation.id`, `user.id` | string |
| `ctxflow.turn` | `int` in [0, 2^63-1] (anything else is skipped, one warning logged) |

String values longer than 256 characters are skipped with one warning. Trust boundary: identity comes from incoming baggage, so it is as trustworthy as the caller that sent it. Do not use it for authorization.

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

## Custody in `ctxflow-otel`

`init()`, `ctxflow-instrument` and `attach()` wrap the exporter in `CustodySpanExporter` (on by default; `CTXFLOW_CUSTODY=off` disables it when a ctxflow collector in your network strips the content). Every span is rebuilt just before export, so no content attribute leaves the process:

| Attribute kind (from the dialect maps) | What is sent |
|---|---|
| `drop`: prompts, completions, messages, document text, tool arguments and results (span and event attributes) | The value is removed. `ctxflow.custody.len.<key>` holds its length in bytes (UTF-8; raw bytes for `bytes` values); with `CTXFLOW_HMAC_KEY` set, `ctxflow.custody.hmac.<key>` holds the hex HMAC-SHA256 of the value (a string as UTF-8, other values as sorted compact JSON; the input starts with a type tag `s:`, `j:` or `b:`, so a string and a list with the same text differ). An empty key counts as no key |
| `filter`: user JSON such as `metadata` or `document.metadata` | Only the keys allowed by `FILTER_ALLOWED_KEYS` / `FILTER_ALLOWED_KEY_PATTERNS` stay (C1 keys), and only with a scalar or a list of scalars as value. A value that is not a JSON object is treated as `drop` |
| Exceptions: `exception.message`, `exception.stacktrace` (dialect `otel-core`, in events) | Same as `drop` |
| Span status description | Removed (the status code stays); `ctxflow.custody.len.status.description` holds its length in bytes |
| Anything else | Unchanged |

The span name is not redacted: do not put content in it. If a span cannot be redacted, it is dropped, an error is logged once and `CustodySpanExporter.dropped_spans` counts it (fail closed). The dropped-attributes counters of the original span are not carried over.

Guarantee: everything that reaches ctxflow went through the custody. ctxflow does not change what other exporters of the same provider receive; for those, set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`). This holds in "processors only" mode (`attach`, or `init()` on an existing provider) too.
