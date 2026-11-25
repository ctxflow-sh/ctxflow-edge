# Changelog

All notable changes to the ctxflow collector distribution (`ghcr.io/oscarrollo/ctxflow-collector`). The distribution version is `dist.version` in `builder-config.yaml` and the image tag; the OpenTelemetry Collector version (OCB) is in the `gomod` lines and in the image label `dev.ctxflow.ocb.version`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `usage` processor (Go, `processors/usageprocessor`, built in by `builder-config.yaml`): scores per trace how much of the retrieved context the answer used (`lexical-overlap-v1`, same algorithm, threshold and shared conformance vectors as the SDK) and emits the `ctxflow.usage` span, for third-party instrumentation (OpenInference, OTel GenAI, OpenLLMetry). It runs before the custody chain, which removes the text after it. Skips traces that already have a usage span; bounded memory (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); evicted traces are never scored. It does not compute item HMAC hashes. `make collector-test` runs the vectors.

### Changed

- `config.gateway.yaml`: the traces pipeline is `memory_limiter` → `usage` → custody chain → `batch`. The image build also copies `collector/processors/usageprocessor`. Do not combine `usage` with the worker route (`usage.enabled: false` there).

## [0.2.0] - 2026-11-24

Based on OpenTelemetry Collector (OCB) 0.165.0.

### Added

- First published image: `linux/amd64` and `linux/arm64`, distroless, non-root. OCI labels `version`, `revision`, `source` and `dev.ctxflow.ocb.version`.
- Optional content route to the local edge worker (`config.worker.yaml`, held in the image as `/etc/ctxflow/worker.yaml`): a second traces pipeline with text for `ctxflow-edge-worker usage`, without custody on purpose. Off unless you add the third `--config`.
- Custody chain generated from the semconv dialect maps (keyed HMAC, lengths in UTF-8 bytes, fail-closed write step).

### Changed

- `dist.version` is the ctxflow distribution version (0.2.0), no longer the OCB version. The image build cross-compiles Go on the builder platform (no QEMU for the Go step).
