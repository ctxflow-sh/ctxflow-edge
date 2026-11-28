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

const DEFAULT_THRESHOLD = 0.2;
const TRUE_FLAGS = new Set(["1", "true", "on", "yes"]);
const FALSE_FLAGS = new Set(["0", "false", "off", "no"]);
// The characters Python `str.strip()` removes. JavaScript `trim()` differs (U+FEFF; no U+001C-U+001F or U+0085).
const PY_SPACE =
  "\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const TRIM = new RegExp(`^[${PY_SPACE}]+|[${PY_SPACE}]+$`, "gu");
const ND = /^\p{Nd}$/u;
const DIGITS = String.raw`\p{Nd}+(?:_\p{Nd}+)*`;
const FLOAT = new RegExp(
  `^[+-]?(?:${DIGITS}(?:\\.(?:${DIGITS})?)?|\\.${DIGITS})(?:[eE][+-]?${DIGITS})?$`,
  "u",
);

/** Trim Unicode white space like Python `str.strip()`. */
export function pyTrim(text: string): string {
  return text.replace(TRIM, "");
}

/** The value 0-9 of a Unicode Nd digit: its offset in the block of consecutive Nd code points, modulo 10. */
function digitValue(char: string): string {
  const code = char.codePointAt(0) ?? 0;
  let start = code;
  while (start > 0 && ND.test(String.fromCodePoint(start - 1))) start -= 1;
  return String((code - start) % 10);
}

/** Read a number with the grammar of Python `float()` (any Nd digit, underscores between digits). */
function parseFloatLiteral(text: string): number {
  if (!FLOAT.test(text)) return Number.NaN;
  const ascii = text.replace(/\p{Nd}/gu, digitValue).replaceAll("_", "");
  return Number(ascii);
}

function flag(raw: string | undefined, variable: string, strict: boolean): boolean {
  const value = pyTrim(raw ?? "").toLowerCase();
  if (!strict) return TRUE_FLAGS.has(value);
  if (value && !TRUE_FLAGS.has(value) && !FALSE_FLAGS.has(value)) {
    throw new ConfigError(variable, `${JSON.stringify(value)} is not valid: use \`on\` or \`off\``);
  }
  return !FALSE_FLAGS.has(value);
}

function threshold(raw: string | undefined): number {
  const text = pyTrim(raw ?? "");
  if (!text) return DEFAULT_THRESHOLD;
  const value = parseFloatLiteral(text);
  if (!(value > 0 && value <= 1)) {
    throw new ConfigError(
      "CTXFLOW_USAGE_THRESHOLD",
      `${JSON.stringify(text)} is not valid: use a number in (0, 1]`,
    );
  }
  return value;
}

/** The ctxflow settings. This SDK computes no usage: it reads the `usage*` variables only to fail on a typo. */
export class Config {
  private constructor(
    readonly deterministicIds: boolean,
    readonly usage: boolean,
    readonly usageThreshold: number,
    readonly usageRetrievalTools: readonly string[],
  ) {}

  /** Read the `CTXFLOW_*` variables of `env`; throws `ConfigError` naming the first invalid one. */
  static fromEnv(env: Env = process.env): Config {
    const tools = (env["CTXFLOW_USAGE_RETRIEVAL_TOOLS"] ?? "")
      .split(",")
      .map(pyTrim)
      .filter((name) => name !== "");
    return new Config(
      flag(env["CTXFLOW_DETERMINISTIC_IDS"], "CTXFLOW_DETERMINISTIC_IDS", false),
      flag(env["CTXFLOW_USAGE"], "CTXFLOW_USAGE", true),
      threshold(env["CTXFLOW_USAGE_THRESHOLD"]),
      [...new Set(tools)].sort(),
    );
  }
}
