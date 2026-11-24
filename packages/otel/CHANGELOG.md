# Changelog

All notable changes to `ctxflow-otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added

- `CTXFLOW_CUSTODY=collector`: the SDK leaves content to your ctxflow collector (what `off` did; `off` still works). Invalid values now raise `ValueError` instead of meaning `on`. A warning is logged in that mode. Fail-closed (ADR-006): when the exporter carries a ctxflow key (`Bearer ctx_` in `OTEL_EXPORTER_OTLP_*HEADERS`) or points at `*.ctxflow.sh`, custody stays on and an error is logged (also with `attach()`); a public non-ctxflow host only warns. With `ctxflow-instrument` an invalid value is logged and the app starts without telemetry.

## [0.2.1] - 2026-11-24

### Changed

- Dependency `ctxflow-semconv>=0.2,<0.3` (was `>=0.1,<0.2`), so it installs with `ctxflow-semconv` 0.2.0. No change in code or API.

## [0.2.0] - 2026-11-22

Not published (no 0.2.0 upload; 0.2.1 is the first release on TestPyPI).

### Added

- Ingestion extras that emit `ingest.*` spans, C1 chunk metadata and deterministic chunk ids: `[llamaindex]`, `[docling]` and `[unstructured]`. Compatibility matrix in the README.
- `conversation()` helper and the `[mcp]` extra (MCP instrumentation from `init()`).
- Auto-instrumentation: OpenTelemetry distro, configurator and the `ctxflow-instrument` command; `attach()` for an existing provider.
- Custody in the SDK exporter: redaction of content, HMAC and length keys.

### Fixed

- Circular import between `init()` and the LlamaIndex extra.
