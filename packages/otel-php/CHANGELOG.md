# Changelog

All notable changes to `ctxflow/otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added

- First version of the PHP SDK, to the SDK specification (`docs/sdk-spec.md`): `Config::fromEnv()` (the four `CTXFLOW_*` variables, Unicode trim and digits), `Ctxflow::init()`, `conversation()` and `Conversation::start()`, the identity span processor (baggage to span attributes), `telemetry.distro.*` in the resource (no resource detectors), OTLP/HTTP protobuf export in batches that is flushed when the process ends, and zero-code start with `OTEL_PHP_AUTOLOAD_ENABLED=true`. No usage scoring, no read-side item identity (the core computes them). `ctxflow/semconv` is the generated `Semconv` class.
- Instrumentation of `openai-php/client` (optional, `suggest` only): `OpenAiInstrumentation::factory()` and `httpClient()` give chat completions and Responses API calls a GenAI span (`gen_ai.*`: model, token usage, input and output messages, `error.type`). A PSR-18 decorator, no PHP extension. Streamed calls are not traced.
- Instrumentation of Laravel Prism (`prism-php/prism` 0.103.x, optional, `suggest` only; ctxflow for Laravel/Prism): the Laravel service provider `CtxflowPrismServiceProvider` (package discovery) decorates the `PrismManager`, and every `Prism::text()` and `Prism::structured()` call, with any Prism provider, gets a GenAI span (model, token usage, input and output messages, `error.type`). `ctxflow/otel` conflicts with `prism-php/prism` below 0.103; an unsupported newer version logs one warning and is not traced. Streams, embeddings, images and audio are not traced.
- `agentTurn($block, $agent)`: runs a block as one `invoke_agent <agent>` span (agent turn), recording and rethrowing exceptions. The openai-php error span uses the provider error code as `error.type`.
