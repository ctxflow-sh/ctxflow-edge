# Changelog

All notable changes to the ctxflow collector distribution (`ghcr.io/oscarrollo/ctxflow-collector`). The distribution version is `dist.version` in `builder-config.yaml` and the image tag; the OpenTelemetry Collector version (OCB) is in the `gomod` lines and in the image label `dev.ctxflow.ocb.version`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.2.0] - 2026-11-24

Based on OpenTelemetry Collector (OCB) 0.165.0.

### Added

- First published image: `linux/amd64` and `linux/arm64`, distroless, non-root. OCI labels `version`, `revision`, `source` and `dev.ctxflow.ocb.version`.
- Optional content route to the local edge worker (`config.worker.yaml`, held in the image as `/etc/ctxflow/worker.yaml`): a second traces pipeline with text for `ctxflow-edge-worker usage`, without custody on purpose. Off unless you add the third `--config`.
- Custody chain generated from the semconv dialect maps (keyed HMAC, lengths in UTF-8 bytes, fail-closed write step).

### Changed

- `dist.version` is the ctxflow distribution version (0.2.0), no longer the OCB version. The image build cross-compiles Go on the builder platform (no QEMU for the Go step).
