/** `CTXFLOW_*` configuration, read from the environment (docs/sdk-spec.md, section 2). */

export type Env = Readonly<Record<string, string | undefined>>;

/** A `CTXFLOW_*` variable has an invalid value. `variable` names it. */
export class ConfigError extends Error {
  constructor(
    readonly variable: string,
    detail: string,
  ) {
    super(`${variable}: ${detail}`);
    this.name = "ConfigError";
  }
}

/** The `OTEL_*` exporter variables the SDK sets when the user did not (section 2.2). */
export const OTEL_ENV_DEFAULTS: Readonly<Record<string, string>> = {
  OTEL_TRACES_EXPORTER: "otlp_proto_http",
  OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
  OTEL_METRICS_EXPORTER: "none",
  OTEL_LOGS_EXPORTER: "none",
};

const TRUE_FLAGS = new Set(["1", "true", "on", "yes"]);
// The characters Python `str.strip()` removes. JavaScript `trim()` differs (U+FEFF; no U+001C-U+001F or U+0085).
const PY_SPACE =
  "\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const TRIM = new RegExp(`^[${PY_SPACE}]+|[${PY_SPACE}]+$`, "gu");

/** Trim Unicode white space like Python `str.strip()`. */
export function pyTrim(text: string): string {
  return text.replace(TRIM, "");
}

function flag(raw: string | undefined): boolean {
  return TRUE_FLAGS.has(pyTrim(raw ?? "").toLowerCase());
}

/** The ctxflow settings. The `CTXFLOW_USAGE*` variables were removed in 0.2.2: they are not read. */
export class Config {
  private constructor(readonly deterministicIds: boolean) {}

  /** Read the `CTXFLOW_*` variables of `env`. */
  static fromEnv(env: Env = process.env): Config {
    return new Config(flag(env["CTXFLOW_DETERMINISTIC_IDS"]));
  }
}
