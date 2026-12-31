# Changelog

All notable changes to `ctxflow-haystack`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

Version aligned with the 0.8.2 release; no changes.

## [0.8.1] - 2026-12-31

Version aligned with the 0.8.1 release; no changes.

## [0.8.0] - 2026-12-29

First release. Requires `ctxflow-otel` 0.8 and `haystack-ai>=3.0,<4`.

### Added

- `instrument_haystack()`, the `CtxflowConnector` component for pipelines, and an entry point for `ctxflow-instrument`.
- An agent run is one turn with its question, answer, model and tokens. Tool calls, retrievers, web searches and rankers send their items, in a pipeline or called directly.
- Text is sent by default. `content=False` or `HAYSTACK_CONTENT_TRACING_ENABLED=false` turns it off.
