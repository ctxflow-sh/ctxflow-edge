# Changelog

All notable changes to `ctxflow/otel-laravel-ai`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.8.2] - 2026-12-31

First release. Requires PHP 8.3, `ctxflow/otel` ^0.8.2, `laravel/ai` ^1.7 and Laravel 12 or 13.

### Added

- GenAI spans for the Laravel AI SDK: each agent prompt (streamed or not) is an `invoke_agent` span, each model step a `chat <model>` span, each tool call an `execute_tool <tool>` span with its call id, and each embeddings request an `embeddings` span. The conversation id and the end user are set when the app gives them.
- Inside `agentTurn()` the run uses the turn span and does not open a second `invoke_agent` span.
- A failed turn, model call, stream or tool ends its span with ERROR and an `error.type`.
- Spans that a stream leaves open are closed at the end of the request or of the queue job.
- Laravel package discovery registers the service provider.
