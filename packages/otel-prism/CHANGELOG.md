# Changelog

All notable changes to `ctxflow/otel-prism`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

Requires `ctxflow/otel` ^0.8.2.

### Changed

- Uses the shared GenAI helpers of `ctxflow/otel`. The spans do not change.

## [0.8.1] - 2026-12-31

Version aligned with the 0.8.1 release; no changes.

## [0.8.0] - 2026-12-29

Requires `ctxflow/otel` ^0.8.

### Changed

- Accepts `prism-php/prism` 0.104, which has two security fixes, next to 0.103.

## [0.7.0] - 2026-12-21

Version aligned with the 0.7.0 release; no changes.

## [0.6.0] - 2026-12-15

Requires `ctxflow/otel` ^0.6.

### Added

- `execute_tool <name>` spans for the tools that Prism calls, with the `ctxflow.tool.*` attributes.
- The package declares its direct dependencies `ctxflow/semconv` and `open-telemetry/api`.

### Changed

- A structured call gives its answer once.

### Fixed

- The span keeps the real finish reason.
- Structured output with Anthropic and the tool call ids are recorded correctly.

## [0.5.0] - 2026-12-12

### Changed

- Requires `ctxflow/otel` ^0.5 (was ^0.3). The package code is unchanged.

## [0.3.1] - 2026-12-05

Version aligned with the 0.3.1 release; no changes.

## [0.3.0] - 2026-12-04

Version aligned with the 0.3.0 release; no changes. `ctxflow/otel-prism` requires `ctxflow/otel` ^0.3.

## [0.2.5] - 2026-12-02

Version aligned with the 0.2.5 release; no changes.

## [0.2.4] - 2026-12-02

Version aligned with the 0.2.4 release; no changes.

## [0.2.3] - 2026-11-30

### Changed

- Packagist page: `authors`, `support` and more keywords. The README links `ctxflow/otel` on Packagist (the relative link did not work there).

## [0.2.2] - 2026-11-29

Version aligned with the 0.2.2 release; no changes.

## [0.2.1] - 2026-11-29

### Added

- First version of ctxflow for Laravel/Prism (`prism-php/prism` 0.103.x): a Laravel service provider (package discovery) decorates the container's `PrismManager`, and every `Prism::text()` and `Prism::structured()` call, with any Prism provider, gets one GenAI `chat` span per LLM call (one per step of a tool loop): model, token usage (cached input included, with `gen_ai.usage.cache_read.input_tokens` and `gen_ai.usage.cache_write.input_tokens`), input and output messages, finish reason, `error.type`. Streams, embeddings, images and audio are not traced.
