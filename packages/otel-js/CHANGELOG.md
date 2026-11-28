# Changelog

All notable changes to `@ctxflow/otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added

- First version of the JavaScript and TypeScript SDK (Node.js 20+), a thin OpenTelemetry distribution on `@opentelemetry/sdk-node`: `Config.fromEnv` (the `CTXFLOW_*` variables, with the Python `float()` grammar and Unicode trim), `conversation()` (conversation, user, session and turn in the baggage; `AsyncLocalStorage`), the identity span processor (baggage to span attributes), `init()` and the zero-code entry `node --import @ctxflow/otel/register`.
- The resource carries `telemetry.distro.name` (`@ctxflow/otel`), `telemetry.distro.version` and `ctxflow.semconv.version` (the `SEMCONV_VERSION` of the contract). No host, process or OS detectors.
- OTLP/HTTP protobuf export, batched. Topologies A (collector) and B (core directly) as in `docs/sdk-spec.md`.
- No usage scoring, no text hashing and no custody: the core computes usage from the text it receives.
- A `ctxflow.turn` above 2^53 - 1 is not copied to a span (an OpenTelemetry JS attribute cannot hold an int64); it is dropped with the warning of an invalid turn. `conversation()` still accepts a `bigint` or digit string up to 2^63 - 1 for the baggage.
