# ctxflow-edge

Everything of ctxflow that runs in the customer's environment: semantic conventions, the OpenTelemetry distribution, the collector, the edge worker and deployment. Licensed under Apache-2.0.

## Layout

| Path | Package | What it is |
|---|---|---|
| `packages/semconv/` | `ctxflow-semconv` | Single source of truth for the contracts (C1-C7), JSON Schema and dialect maps |
| `packages/otel/` | `ctxflow-otel` | OpenTelemetry distribution for Python |
| `packages/worker/` | `ctxflow-edge-worker` | Edge worker: usage evaluator, observers, MCP gateway, connectors |

`collector/` (OCB manifest and config) and `deploy/` (compose and Helm) are added with their milestones.

## Run locally

Requires [uv](https://docs.astral.sh/uv/) ≥ 0.12.

```sh
make install     # uv sync --all-packages
make check       # lint + format check + mypy --strict
make fmt         # fix lint and format
```

CI runs `make lint` and `make typecheck` on every push to `main` and on every pull request.
