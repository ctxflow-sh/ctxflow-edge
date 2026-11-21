# ctxflow-edge

Everything of ctxflow that runs in the customer's environment: semantic conventions, the OpenTelemetry distribution, the collector, the edge worker and deployment. Licensed under Apache-2.0.

## Layout

| Path | Package | What it is |
|---|---|---|
| `packages/semconv/` | `ctxflow-semconv` | Single source of truth for the contracts (C1-C7), JSON Schema and dialect maps |
| `packages/otel/` | `ctxflow-otel` | OpenTelemetry distribution for Python |
| `packages/worker/` | `ctxflow-edge-worker` | Edge worker: usage evaluator, observers, MCP gateway, connectors |

`tools/` holds dev-only scripts, not shipped in any package. `collector/` (OCB manifest and config) and `deploy/` (compose and Helm) are added with their milestones.

## Run locally

Requires [uv](https://docs.astral.sh/uv/) ≥ 0.12.

```sh
make install     # uv sync --all-packages
make check       # lint + format check + mypy --strict + generated files up to date
make fmt         # fix lint and format
make gen         # regenerate the semconv outputs from the registry
```

CI runs `make lint`, `make typecheck` and `make gen-check` on every push to `main` and on every pull request.

## Semantic conventions

The registry in `packages/semconv/registry/` (YAML, format in its `README.md`) is the only place where attribute keys, span names and enums are written. `tools/semconv_gen.py` generates from it:

| Output | Used by |
|---|---|
| `packages/semconv/src/ctxflow_semconv/_generated.py` | Python: `from ctxflow_semconv import SOURCE_ID, IdMode` |
| `packages/semconv/src/ctxflow_semconv/schema/ctxflow-attributes.schema.json` | Validation of a span's `attributes` (`ctxflow_semconv.attributes_schema()`); unknown `ctxflow.*` keys are errors |
| `packages/semconv/generated/ts/semconv.ts` | `ctxflow-core`, copied at a fixed tag; also has the dialect maps |

The dialect maps (`registry/dialects/`) list the keys of OpenInference, OTel GenAI and OpenLLMetry that carry content, each with a pinned convention version. They are generated as `DIALECTS` (Python, TS and `content-keys.json`). `ctxflow_semconv.content_kind(key)` and `isContentKey`/`contentKind` in TS give the same answer from the same compiled patterns.

Change the YAML, run `make gen` and commit the registry and the outputs together. Never edit the outputs by hand.
