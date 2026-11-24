# Changelog

All notable changes to `ctxflow-semconv`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [0.2.0] - 2026-11-24

### Added

- C5: `ctxflow.usage.not_evaluated` (enum `UsageNotEvaluated`, `no_text`) and `ctxflow.usage.skipped_items`: a usage span that reports a turn the worker could not evaluate.
- Spans `index.change` (index observer, signal S4) and `source.version` (source observer, signal S10), with their observer attributes.
- JSON Schema of the index adapter (`adapter.schema.json`), shipped with the package.
- `ambiguous` member in the C6 `SourceState` enum (several source versions fit the same indexed content).
- Registry notes for the observer attributes (`packages/semconv/registry/README.md`).

### Changed

- Generated files carry version 0.2.0 (`SEMCONV_VERSION` in TypeScript, schema `$id`, `content-keys.json`). `ctxflow-otel` 0.2.1 requires `ctxflow-semconv>=0.2,<0.3`.

## [0.1.0] - 2026-11-21

First version, not published: C1-C7 constants, JSON Schema of the span attributes and the content-key maps for OpenInference, OTel GenAI and OpenLLMetry, generated from one registry.
