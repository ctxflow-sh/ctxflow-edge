# Changelog

All notable changes to `@ctxflow/semconv`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

The constants and the key lists come from the same registry as the Python package `ctxflow-semconv`: their changes are in `packages/semconv/CHANGELOG.md`. This file lists the changes of the npm package itself.

## [Unreleased]

## [0.8.2] - 2026-12-31

Version aligned with the 0.8.2 release; no changes.

## [0.8.1] - 2026-12-31

Version aligned with the 0.8.1 release; no changes.

## [0.8.0] - 2026-12-29

### Added

- The constants of `ctxflow.selection.*`, `ctxflow.source_modified_at`, `ctxflow.prompt.name` and `ctxflow.prompt.version`. See `packages/semconv/CHANGELOG.md`.

## [0.7.0] - 2026-12-21

Version aligned with the 0.7.0 release; no changes.

## [0.6.0] - 2026-12-15

Same constants as `ctxflow-semconv` 0.6.0: no key is added, removed or renamed. The package description says C1-C9.

## [0.5.0] - 2026-12-12

Same constants as `ctxflow-semconv` 0.5.0: see `packages/semconv/CHANGELOG.md` for the new `ctxflow.*` keys and enums (for example `CONVERSATION_ID`, `END_USER_ID`, `AGENT_OPERATION`, `LLM_*`, `TOOL_*`, `INGEST_OPERATION`, `CALL_*`, `AgentOperation`, `LlmOperation`, `ToolKind`, `IngestOperation`, `CallProtocol`, `CallStatus`).

### Removed

- `DIALECTS`, `contentKind()` and `isContentKey()`: the dialect maps are gone from the registry. `isGatedKey()` stays. See the [migration note](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.5.0/docs/migration-span-wrappers.md).

### Changed

- The package description and the README no longer mention the content-key maps.

## [0.3.1] - 2026-12-05

Version aligned with the 0.3.1 release; no changes.

## [0.3.0] - 2026-12-04

Version aligned with the 0.3.0 release. The generated constants add the C8 keys, `ArtifactBasis`, `STEP_SPAN_FMT` and `BAGGAGE_KEYS` (see `packages/semconv/CHANGELOG.md`).

## [0.2.5] - 2026-12-02

Version aligned with the 0.2.5 release; no changes.

## [0.2.4] - 2026-12-02

### Deprecated

- The C7 keys and the `DataOmissionKind.STALE_DATA` member that the registry marks deprecated (see `packages/semconv/CHANGELOG.md`). They stay in the constants.

### Added

- `SOURCE_TITLE`, `CONVERSATION_TITLE`, `GATED_KEYS` and `isGatedKey(key)` (see `packages/semconv/CHANGELOG.md`).

## [0.2.3] - 2026-11-30

### Changed

- npm package page: `author` and more keywords.

## [0.2.2] - 2026-11-29

### Added

- First npm release: ES module with types (`dist/semconv.js`, `dist/semconv.d.ts`), Node.js 18+, no runtime dependencies. `SEMCONV_VERSION` equals the package version.
