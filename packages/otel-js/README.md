# @ctxflow/otel

ctxflow for Node.js and TypeScript: a thin OpenTelemetry distribution. It reads `CTXFLOW_*`, puts the conversation and the user on every span, declares itself in the resource and exports the spans to ctxflow over OTLP/HTTP protobuf. It does no usage scoring, hashing or masking: text and ids leave as the app wrote them, and the core computes the rest. The behaviour is the one of the [SDK specification](../../docs/sdk-spec.md), the same as the Python SDK `ctxflow-otel`.

Requires Node.js 20+. Apache-2.0.

## Use it

Zero code (the SDK starts before your app and flushes at exit):

```sh
npm install @ctxflow/otel
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318   # the collector, or the core URL; the SDK adds /v1/traces
node --import @ctxflow/otel/register app.js
```

With the core directly, add `OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<api key>"`.

Or in code:

```ts
import { conversation, init } from "@ctxflow/otel";

const sdk = init(); // idempotent; reads CTXFLOW_* and OTEL_*; throws on an invalid CTXFLOW_* value

await conversation("conv-1", { userId: "u1", turn: 0 }, async () => {
  // every span started in here, also after an await, carries the identity
});

await sdk.shutdown(); // flush the batch before the process exits
```

`conversation(id, options?, fn)` returns what `fn` returns. Values must be non-empty, without surrounding white space, at most 256 characters; `turn` is an integer in [0, 2^63 - 1] (a `number` up to 2^53 - 1, or a `bigint` or digit string beyond). A bad value throws a `TypeError` that names the argument. `init()` throws on `OTEL_SDK_DISABLED=true` and on `OTEL_CONFIG_FILE`, and warns when `OTEL_PROPAGATORS` has no `baggage`. Export errors (core down, wrong key) are logged, never thrown into your code; `shutdown()` rejects when the last export fails.

A `ctxflow.turn` above 2^53 - 1 is not copied to a span (an OpenTelemetry JS attribute cannot hold an int64): it is dropped with one warning, like an invalid turn.

## Wire your LLM library

The SDK does not wrap LLM libraries: it installs the OpenTelemetry pipeline, and the instrumentation of your library sends its spans through it. Call `init()` (or use `--import`) first.

- **OpenInference.** Install the instrumentation of your library, for example `@arizeai/openinference-instrumentation-openai`. In ES modules, patch the class by hand: `new OpenAIInstrumentation().manuallyInstrument(OpenAI)`. A turn is the span of kind `AGENT` or `CHAIN` that holds the calls (`@arizeai/openinference-core` or the OpenTelemetry API, with `openinference.span.kind`). See `examples/js`.
- **Vercel AI SDK.** AI SDK 7: install `@ai-sdk/otel` and call `registerTelemetry(new OpenTelemetry())` once at start-up; calls then emit OTel GenAI spans. AI SDK 6 and older: pass `experimental_telemetry: { isEnabled: true }` to each call.
- **OpenLLMetry (Traceloop).** Do not call `traceloop.initialize()`: it installs its own provider. Use the instrumentation packages (for example `@traceloop/instrumentation-openai`) and register them with `registerInstrumentations` from `@opentelemetry/instrumentation` after `init()`.
- **MCP.** `@arizeai/openinference-instrumentation-mcp` propagates the trace context and the baggage (so the identity) in MCP calls.

## Settings

The SDK reads `CTXFLOW_*` only to fail at start-up on a typo (`CTXFLOW_USAGE`, `CTXFLOW_USAGE_THRESHOLD`); it has no scorer. `OTEL_*` variables are read by the OpenTelemetry SDK. The SDK sets `OTEL_TRACES_EXPORTER`, `OTEL_EXPORTER_OTLP_PROTOCOL`, `OTEL_METRICS_EXPORTER=none` and `OTEL_LOGS_EXPORTER=none` when you did not. See section 2 of the specification.

The resource has `service.name`, your `OTEL_RESOURCE_ATTRIBUTES`, `telemetry.sdk.*`, `telemetry.distro.name` (`@ctxflow/otel`), `telemetry.distro.version` and `ctxflow.semconv.version`, and nothing else.

## Tests

`make test-js` runs the conformance vectors (`config.json`, `identity.json`); `make conformance-compare` plays the scenarios with the JS driver and compares them with the goldens.
