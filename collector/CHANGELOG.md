# Changelog

All notable changes to the ctxflow collector distribution (`ghcr.io/ctxflow-sh/ctxflow-collector`). The distribution version is `dist.version` in `builder-config.yaml` and the image tag; the OpenTelemetry Collector version (OCB) is in the `gomod` lines and in the image label `dev.ctxflow.ocb.version`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.8.2] - 2026-12-31

Version aligned with the 0.8.2 release; no changes.

## [0.8.1] - 2026-12-31

Version aligned with the 0.8.1 release; no changes.

## [0.8.0] - 2026-12-29

Version aligned with the 0.8.0 release; no changes.

## [0.7.0] - 2026-12-21

Version aligned with the 0.7.0 release; no changes.

## [0.6.0] - 2026-12-15

### Changed

- **Breaking:** the OTLP receivers (gRPC `:4317`, HTTP `:4318`) require a bearer token, `CTXFLOW_COLLECTOR_TOKEN`, through the upstream `bearertokenauth` extension. A request without a valid token gets HTTP `401` or gRPC `Unauthenticated`. If the variable is unset or empty, the collector does not start. The health check (`:13133`) needs no token. Apps send the token with `OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"`.

### Added

- `collector/config.tls.yaml`: an optional overlay (an extra `--config`) that serves the receivers over TLS with `CTXFLOW_COLLECTOR_TLS_CERT_FILE` and `CTXFLOW_COLLECTOR_TLS_KEY_FILE`.

## [0.5.0] - 2026-12-12

Version aligned with the 0.5.0 release; no changes.

## [0.3.1] - 2026-12-05

Version aligned with the 0.3.1 release; no changes.

## [0.3.0] - 2026-12-04

Version aligned with the 0.3.0 release; no changes.

## [0.2.5] - 2026-12-02

Version aligned with the 0.2.5 release; no changes.

## [0.2.4] - 2026-12-02

Version aligned with the 0.2.4 release; no changes.

## [0.2.3] - 2026-11-30

Version aligned with the 0.2.3 release; no changes.

## [0.2.2] - 2026-11-29

### Removed

- **The `usage` processor.** The distribution is built from upstream components only (no own Go module). ctxflow no longer judges whether the answer used a retrieved chunk. `config.gateway.yaml` is now `memory_limiter` → `batch` → OTLP/HTTP to the core.

### Upgrading

- A collector config that still lists `usage` (under `processors` and in the pipeline) is rejected by the collector at start-up (`unknown type: "usage"`): remove both before you update the image. `make collector-test` is gone.

## [0.2.1] - 2026-11-29

### Changed

- The `usage` processor skips a LlamaIndex workflow `StopEvent(...)` repr as the answer, with the same rule as the Python SDK. Rebuilt on the same OCB 0.165.0.
- The image moves to `ghcr.io/ctxflow-sh/ctxflow-collector` (the repository moved to the `ctxflow-sh` organization). The Go module of the processor is now `github.com/ctxflow-sh/ctxflow-edge/collector/processors/usageprocessor`.

## [0.2.0] - 2026-11-26

First release. Based on OpenTelemetry Collector (OCB) 0.165.0; built from upstream components plus one own Go module (`processors/usageprocessor`). `dist.version` is the ctxflow distribution version (0.2.0), not the OCB version.

### Added

- **One config.** `config.gateway.yaml` (the image `CMD`, `/etc/ctxflow/config.yaml`): `memory_limiter` → `usage` → `batch` → OTLP/HTTP to the core. Text and chunk ids reach the core as sent; no key is needed. There is no custody config: if your data must not leave your network, run ctxflow self-hosted. The upstream `transform`, `attributes` and `filter` processors are built into the distribution for your own rules.
- **`usage` processor:** scores per trace how much of the retrieved context the answer used (`lexical-overlap-v1`, same algorithm, threshold and shared conformance vectors as the SDK) and emits the `ctxflow.usage` span, for third-party instrumentation (OpenInference, OTel GenAI, OpenLLMetry). Skips traces that already have a usage span; bounded memory (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); chunk ids leave as stored. `make collector-test` runs the vectors.
- Image `ghcr.io/ctxflow-sh/ctxflow-collector`: `linux/amd64` and `linux/arm64`, distroless, non-root, OCI labels `version`, `revision`, `source` and `dev.ctxflow.ocb.version`. The Go build cross-compiles on the builder platform.
- `make collector-run` and `make collector-validate` (default config).

### Notes

- Pre-release builds had an optional content route to an edge worker (`config.worker.yaml`, `/etc/ctxflow/worker.yaml`). The worker is retired and the route is not in any release: a collector started with `--config=/etc/ctxflow/worker.yaml` does not start. To check that the core accepts the collector's key, run `ctxflow-otel check` with the same `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`.
- The `usage` processor no longer accepts `ids`: remove `ids: plain|hmac` from copied configs, otherwise the collector fails with "has invalid keys: ids".
