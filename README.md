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

## Python SDK (`ctxflow-otel`)

Adds identity (`session.id`, `gen_ai.conversation.id`, `user.id`, `ctxflow.turn` from baggage) and custody (content never leaves the process; only `ctxflow.custody.len.*` and optional HMACs do) to the OpenTelemetry SDK. Install the OpenInference/Traceloop instrumentations you need yourself; ctxflow loads none.

Three integration levels:

```sh
# 0 lines of code: opentelemetry-instrument with the ctxflow distro and configurator
OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 ctxflow-instrument python app.py
```

```python
# 1 line: same configurator, in process
import ctxflow_otel

ctxflow_otel.init()
```

```python
# Processors only: you own the TracerProvider
ctxflow_otel.attach(provider)
```

- Exporter: `OTEL_TRACES_EXPORTER` defaults to `otlp_proto_http` (`OTEL_EXPORTER_OTLP_*` apply). Only traces are shipped for now, so `OTEL_METRICS_EXPORTER` and `OTEL_LOGS_EXPORTER` default to `none`. User values win.
- `CTXFLOW_CUSTODY` (`on`/`off`, default `on`) and `CTXFLOW_HMAC_KEY` (optional secret for the HMAC that replaces dropped content).
- `init()` and `ctxflow-instrument` use one code path, `CtxflowConfigurator`, a subclass of the SDK's `_OTelSDKConfigurator` (private by name, but the extension point upstream documents for distros). With `OTEL_CONFIG_FILE` set it raises, because declarative configuration ignores the ctxflow processors.
- If an SDK provider already exists, `init()` behaves like `attach()`.

Guarantee in "processors only" mode (`attach`, or `init()` on an existing provider): everything that reaches ctxflow passed the custody. ctxflow does not change what the other exporters of the same provider receive. To keep content from them too, use the vendor flags as a complement: OpenInference `OPENINFERENCE_HIDE_*` (e.g. `OPENINFERENCE_HIDE_INPUTS`, `OPENINFERENCE_HIDE_OUTPUTS`) and Traceloop `TRACELOOP_TRACE_CONTENT=false`.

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

```python
import ctxflow_otel

ctxflow_otel.init()  # idempotent; returns the TracerProvider
```

`init()` installs a `TracerProvider` (resource with `service.name` plus `telemetry.distro.name/version`), an OTLP/HTTP exporter behind a `BatchSpanProcessor`. Propagators are left to `OTEL_PROPAGATORS` (default `tracecontext,baggage`). If an SDK `TracerProvider` is already the global one, `init()` adds the processors to it (with a warning); a non-SDK provider is an error. Configuration comes only from the standard `OTEL_*` variables (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, ...) and:

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_CUSTODY` | `on` | Content custody on/off (placeholder until the custody processor lands) |
| `CTXFLOW_HMAC_KEY` | unset | Secret used to hash content under custody |

`IdentityProcessor` copies these baggage entries to every span at start. The baggage key is the span attribute key:

| Baggage key / attribute | Type |
|---|---|
| `session.id`, `gen_ai.conversation.id`, `user.id` | string |
| `ctxflow.turn` | `int` in [0, 2^63-1] (anything else is skipped, one warning logged) |

String values longer than 256 characters are skipped with one warning. Trust boundary: identity comes from incoming baggage, so it is as trustworthy as the caller that sent it. Do not use it for authorization.

With an existing `TracerProvider`, call `ctxflow_otel.add_processors(provider)` instead of `init()` (idempotent per provider).

## Custody in `ctxflow-otel`

`ctxflow_otel.init()` wraps its OTLP exporter in `CustodySpanExporter` (on by default; `CTXFLOW_CUSTODY=off` disables it when a ctxflow collector in your network strips the content). Every span is rebuilt just before export, so no content attribute leaves the process:

| Attribute kind (from the dialect maps) | What is sent |
|---|---|
| `drop`: prompts, completions, messages, document text, tool arguments and results (span and event attributes) | The value is removed. `ctxflow.custody.len.<key>` holds its length in bytes (UTF-8; raw bytes for `bytes` values); with `CTXFLOW_HMAC_KEY` set, `ctxflow.custody.hmac.<key>` holds the hex HMAC-SHA256 of the value (a string as UTF-8, other values as sorted compact JSON; the input starts with a type tag `s:`, `j:` or `b:`, so a string and a list with the same text differ). An empty key counts as no key |
| `filter`: user JSON such as `metadata` or `document.metadata` | Only the keys allowed by `FILTER_ALLOWED_KEYS` / `FILTER_ALLOWED_KEY_PATTERNS` stay (C1 keys), and only with a scalar or a list of scalars as value. A value that is not a JSON object is treated as `drop` |
| Exceptions: `exception.message`, `exception.stacktrace` (dialect `otel-core`, in events) | Same as `drop` |
| Span status description | Removed (the status code stays); `ctxflow.custody.len.status.description` holds its length in bytes |
| Anything else | Unchanged |

The span name is not redacted: do not put content in it. If a span cannot be redacted, it is dropped, an error is logged once and `CustodySpanExporter.dropped_spans` counts it (fail closed). The dropped-attributes counters of the original span are not carried over.

Guarantee: everything that reaches ctxflow went through the custody. ctxflow does not change what other exporters of the same provider receive; for those, set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`). The "processors only" mode (`add_processors`) does not install the exporter wrapper yet; the configurator task adds it.
