/** `init()`: install the OpenTelemetry Node SDK with the ctxflow pipeline (docs/sdk-spec.md, sections 2, 3 and 5). */
import { DiagConsoleLogger, DiagLogLevel, diag } from "@opentelemetry/api";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import {
  resourceAttributesEnvDetector,
  resourceFromAttributes,
  serviceNameEnvDetector,
  type ResourceDetector,
} from "@opentelemetry/resources";
import { NodeSDK } from "@opentelemetry/sdk-node";
import {
  BatchSpanProcessor,
  ConsoleSpanExporter,
  SimpleSpanProcessor,
  type BatchSpanProcessorOptions,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace";
import { RESOURCE_SEMCONV_VERSION, SEMCONV_VERSION } from "@ctxflow/semconv";
import { Config, OTEL_ENV_DEFAULTS, pyTrim } from "./config.js";
import { IdentityProcessor } from "./identity.js";
import { VERSION } from "./version.js";

export const DISTRO_NAME = "@ctxflow/otel";

/** `init()` found a tracer provider that is not its own: it cannot add the identity processor to it. */
export class ProviderConflictError extends Error {
  constructor() {
    super(
      "@ctxflow/otel: a tracer provider is already registered, and an OpenTelemetry JS provider takes no " +
        "processors after it is built. Call init() before any other OpenTelemetry setup, or add " +
        "`new IdentityProcessor()` as the first span processor of your own provider.",
    );
    this.name = "ProviderConflictError";
  }
}

const DEFAULT_SERVICE = resourceFromAttributes({ "service.name": "unknown_service" });
/** The distro attributes go last, so they win over `OTEL_RESOURCE_ATTRIBUTES`. */
const DISTRO_RESOURCE = resourceFromAttributes({
  "telemetry.distro.name": DISTRO_NAME,
  "telemetry.distro.version": VERSION,
  [RESOURCE_SEMCONV_VERSION]: SEMCONV_VERSION,
});
const detector = (resource: ReturnType<typeof resourceFromAttributes>): ResourceDetector => ({
  detect: () => resource,
});

let started: NodeSDK | undefined;

/** The entry of the API global that `trace.setGlobalTracerProvider` fills; set whatever the sampler is. */
function apiGlobal(key: string): unknown {
  const api: unknown = Reflect.get(globalThis, Symbol.for("opentelemetry.js.api.1"));
  return typeof api === "object" && api !== null ? Reflect.get(api, key) : undefined;
}

function hasForeignProvider(): boolean {
  return apiGlobal("trace") !== undefined;
}

/** True when the app (or `OTEL_LOG_LEVEL`) already set a diagnostics logger. */
function hasDiagLogger(): boolean {
  return apiGlobal("diag") !== undefined;
}

function number(name: string): number | undefined {
  const value = Number(process.env[name]);
  return process.env[name]?.trim() && Number.isFinite(value) ? value : undefined;
}

/** `OTEL_BSP_*` as batch processor options (the processor built by hand does not read them). */
function batchOptions(): Omit<BatchSpanProcessorOptions, "exporter"> {
  const options: Omit<BatchSpanProcessorOptions, "exporter"> = {};
  const delay = number("OTEL_BSP_SCHEDULE_DELAY");
  const queue = number("OTEL_BSP_MAX_QUEUE_SIZE");
  const batch = number("OTEL_BSP_MAX_EXPORT_BATCH_SIZE");
  const timeout = number("OTEL_BSP_EXPORT_TIMEOUT");
  if (delay !== undefined) options.scheduledDelayMillis = delay;
  if (queue !== undefined) options.maxQueueSize = queue;
  if (batch !== undefined) options.maxExportBatchSize = batch;
  if (timeout !== undefined) options.exportTimeoutMillis = timeout;
  return options;
}

/** The exporters of `OTEL_TRACES_EXPORTER`: OTLP proto when unset, `none` and `console` as the user asked. */
function exportProcessors(): SpanProcessor[] {
  const names = (process.env["OTEL_TRACES_EXPORTER"] ?? "otlp")
    .split(",")
    .map((n) => pyTrim(n).toLowerCase());
  const processors: SpanProcessor[] = [];
  for (const name of new Set(names)) {
    if (name === "otlp" || name === "otlp_proto_http") {
      processors.push(
        new BatchSpanProcessor({ exporter: new OTLPTraceExporter(), ...batchOptions() }),
      );
    } else if (name === "console") {
      processors.push(new SimpleSpanProcessor({ exporter: new ConsoleSpanExporter() }));
    } else if (name !== "none" && name !== "") {
      console.warn(
        `ctxflow: OTEL_TRACES_EXPORTER=${name} is not supported by this SDK and is ignored`,
      );
    }
  }
  return processors;
}

/**
 * Install the tracer provider: identity processor, then the exporters (a batch processor over an
 * OTLP/HTTP protobuf exporter by default; `OTEL_BSP_*` and `OTEL_TRACES_EXPORTER` are honoured).
 * Idempotent: a second call returns the first SDK. Throws `ProviderConflictError` when another tracer provider is registered, and `Error` on
 * `OTEL_SDK_DISABLED=true` and on `OTEL_CONFIG_FILE`. Call `shutdown()` before exit to flush the batch.
 */
export function init(): NodeSDK {
  if (started !== undefined) return started;
  Config.fromEnv(); // this SDK has no settings to apply today
  const env = process.env;
  if (pyTrim(env["OTEL_SDK_DISABLED"] ?? "").toLowerCase() === "true") {
    throw new Error("@ctxflow/otel: OTEL_SDK_DISABLED=true, so init() cannot install the SDK");
  }
  if (env["OTEL_CONFIG_FILE"]) {
    throw new Error(
      "@ctxflow/otel: OTEL_CONFIG_FILE is not supported: its processors would drop the identity",
    );
  }
  if (hasForeignProvider()) throw new ProviderConflictError();
  // OTEL_TRACES_EXPORTER is not written: its spec default (`otlp_proto_http`) is not a value Node.js accepts.
  for (const [key, value] of Object.entries(OTEL_ENV_DEFAULTS)) {
    if (key !== "OTEL_TRACES_EXPORTER") env[key] ??= value;
  }
  // Export errors are logged by the exporter at WARN: show them unless the app chose its own logging.
  if (env["OTEL_LOG_LEVEL"] === undefined && !hasDiagLogger()) {
    diag.setLogger(new DiagConsoleLogger(), DiagLogLevel.WARN);
  }
  const propagators = env["OTEL_PROPAGATORS"]?.split(",").map(pyTrim);
  if (propagators !== undefined && !propagators.some((name) => name.toLowerCase() === "baggage")) {
    console.warn(
      "ctxflow: OTEL_PROPAGATORS has no `baggage`: the identity will not cross service boundaries",
    );
  } else if (propagators?.some((name) => name !== "baggage" && name.toLowerCase() === "baggage")) {
    console.warn(
      "ctxflow: OTEL_PROPAGATORS must spell `baggage` in lower case: the OpenTelemetry SDK ignores other spellings",
    );
  }
  // No span attribute count limit (the OpenTelemetry default is 128), unless the user set one:
  // `spanLimits` in code would override the variables.
  const userLimit = ["OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT", "OTEL_ATTRIBUTE_COUNT_LIMIT"].some(
    (name) => pyTrim(env[name] ?? "") !== "",
  );
  const sdk = new NodeSDK({
    ...(userLimit ? {} : { spanLimits: { attributeCountLimit: Infinity } }),
    // No host, process or OS detectors: only the user's `OTEL_*` resource variables and the distro.
    resourceDetectors: [
      detector(DEFAULT_SERVICE),
      resourceAttributesEnvDetector,
      serviceNameEnvDetector,
      detector(DISTRO_RESOURCE),
    ],
    spanProcessors: [new IdentityProcessor(), ...exportProcessors()],
    metricReaders: [], // only traces are shipped
    logRecordProcessors: [],
  });
  sdk.start();
  started = sdk;
  return sdk;
}

/** Flush and stop the SDK `init()` installed (call it before `process.exit()`); a no-op before `init()`. */
export async function shutdown(): Promise<void> {
  await started?.shutdown();
}
