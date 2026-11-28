/** `init()`: install the OpenTelemetry Node SDK with the ctxflow pipeline (docs/sdk-spec.md, sections 2, 3 and 5). */
import { readFileSync } from "node:fs";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import {
  resourceAttributesEnvDetector,
  resourceFromAttributes,
  serviceNameEnvDetector,
  type ResourceDetector,
} from "@opentelemetry/resources";
import { NodeSDK } from "@opentelemetry/sdk-node";
import { BatchSpanProcessor } from "@opentelemetry/sdk-trace";
import { SEMCONV_VERSION } from "@ctxflow/semconv";
import { Config, OTEL_ENV_DEFAULTS, pyTrim } from "./config.js";
import { IdentityProcessor } from "./identity.js";

export const DISTRO_NAME = "@ctxflow/otel";
/** Resource attribute with the version of the conventions (`SEMCONV_VERSION`) this SDK writes. */
export const SEMCONV_VERSION_ATTRIBUTE = "ctxflow.semconv.version";

function readVersion(): string {
  const manifest: unknown = JSON.parse(
    readFileSync(new URL("../package.json", import.meta.url), "utf8"),
  );
  if (
    typeof manifest === "object" &&
    manifest !== null &&
    "version" in manifest &&
    typeof manifest.version === "string"
  ) {
    return manifest.version;
  }
  throw new Error("@ctxflow/otel: package.json has no version");
}

/** The distro attributes go last, so they win over `OTEL_RESOURCE_ATTRIBUTES`. */
const distroDetector: ResourceDetector = {
  detect: () =>
    resourceFromAttributes({
      "telemetry.distro.name": DISTRO_NAME,
      "telemetry.distro.version": readVersion(),
      [SEMCONV_VERSION_ATTRIBUTE]: SEMCONV_VERSION,
    }),
};

let started: NodeSDK | undefined;

/**
 * Install the tracer provider: identity processor, then a batch processor over an OTLP/HTTP protobuf
 * exporter (`OTEL_EXPORTER_OTLP_*`). Idempotent: a second call returns the first SDK. Throws on an
 * invalid `CTXFLOW_*` value, on `OTEL_SDK_DISABLED=true` and on `OTEL_CONFIG_FILE`. Call
 * `shutdown()` on the result before exit to flush the batch.
 */
export function init(env: NodeJS.ProcessEnv = process.env): NodeSDK {
  if (started !== undefined) return started;
  Config.fromEnv(env); // this SDK has no settings to apply: it only fails fast on a typo
  if (pyTrim(env["OTEL_SDK_DISABLED"] ?? "").toLowerCase() === "true") {
    throw new Error("@ctxflow/otel: OTEL_SDK_DISABLED=true, so init() cannot install the SDK");
  }
  if (env["OTEL_CONFIG_FILE"]) {
    throw new Error(
      "@ctxflow/otel: OTEL_CONFIG_FILE is not supported: its processors would drop the identity",
    );
  }
  for (const [key, value] of Object.entries(OTEL_ENV_DEFAULTS)) env[key] ??= value;
  const propagators = env["OTEL_PROPAGATORS"];
  if (
    propagators !== undefined &&
    !propagators.split(",").some((name) => name.trim() === "baggage")
  ) {
    console.warn(
      "ctxflow: OTEL_PROPAGATORS has no `baggage`: the identity will not cross service boundaries",
    );
  }
  const sdk = new NodeSDK({
    // No host, process or OS detectors: only the user's `OTEL_*` resource variables and the distro.
    resourceDetectors: [resourceAttributesEnvDetector, serviceNameEnvDetector, distroDetector],
    spanProcessors: [
      new IdentityProcessor(),
      new BatchSpanProcessor({ exporter: new OTLPTraceExporter() }),
    ],
  });
  sdk.start();
  started = sdk;
  return sdk;
}
