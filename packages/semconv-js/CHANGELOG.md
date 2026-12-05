# Changelog

All notable changes to `@ctxflow/semconv`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

The constants and the dialect maps come from the same registry as the Python package `ctxflow-semconv`: their changes are in `packages/semconv/CHANGELOG.md`. This file lists the changes of the npm package itself.

## [Unreleased]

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
