# Changelog

All notable changes to `langchain-ctxflow`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

Version aligned with the 0.8.2 release; no changes.

## [0.8.1] - 2026-12-31

Version aligned with the 0.8.1 release; no changes.

## [0.8.0] - 2026-12-29

First release. Requires `ctxflow-otel[langchain]` 0.8 and `langchain>=1.2.13,<2`.

### Added

- `CtxflowMiddleware` for `create_agent`: each run of the agent is a turn, with its conversation (`thread_id`) and its end user (`end_user_id`, a text or a function of the LangGraph `Runtime`). It starts the SDK and the LangChain instrumentation.
