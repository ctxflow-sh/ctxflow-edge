/**
 * Scores of a trace: `score()` sends one to `POST /v1/scores`; `recordEvaluation()` adds one to the
 * active span as the OpenTelemetry `gen_ai.evaluation.result` event.
 */
import { readFileSync } from "node:fs";
import { request as httpRequest, type IncomingMessage, type RequestOptions } from "node:http";
import { request as httpsRequest } from "node:https";
import { setTimeout as sleep } from "node:timers/promises";
import {
  context,
  createContextKey,
  diag,
  isSpanContextValid,
  trace,
  TraceFlags,
} from "@opentelemetry/api";
import {
  GEN_AI_EVALUATION_EVENT,
  GEN_AI_EVALUATION_EXPLANATION,
  GEN_AI_EVALUATION_NAME,
  GEN_AI_EVALUATION_SCORE_VALUE,
} from "@ctxflow/semconv";
import { warnOnce, warnVisible } from "./active-span.js";
import { pyTrim, type Env } from "./config.js";
import { VERSION } from "./version.js";

export interface ScoreOptions {
  /** The span the score is about: 16 hex characters. */
  spanId?: string;
  /** The item of that span the score is about (needs `spanId`). */
  itemRef?: string;
  comment?: string;
  /** Who scored: the end user of your application (default) or your own code. */
  source?: "end_user" | "api";
  author?: string;
}

const TIMEOUT_MS = 2000; // per attempt, in total
const RETRY_DELAY_MS = 200;
const MAX_RETRY_DELAY_MS = 1000; // cap of `Retry-After`
const ATTEMPTS = 2;
const BODY_LIMIT = 65_536;
const REASON_LIMIT = 200;
const FRAGMENT = 8; // a reason with this many characters in a row of a secret is withheld
const CODE_LIMIT = 1_000_000;
const RETRIED = new Set([
  "ECONNREFUSED",
  "ECONNRESET",
  "ECONNABORTED",
  "EPIPE",
  "ENOTFOUND",
  "EAI_AGAIN",
  "EHOSTUNREACH",
  "ENETUNREACH",
]);
const TRACE_ID = /^(?!0{32})[0-9a-fA-F]{32}$/;
const SPAN_ID = /^(?!0{16})[0-9a-fA-F]{16}$/;

/**
 * The context key of `suppressTracing()` of `@opentelemetry/core`, which is not a dependency of
 * this package. Keys are global symbols of their description, so instrumentations read this one.
 */
const SUPPRESS_TRACING = createContextKey("OpenTelemetry SDK Context Key SUPPRESS_TRACING");

/** An argument of `score()` is not valid. The message names it and never holds its value. */
class Invalid extends Error {}

interface Target {
  url: URL;
  headers: Record<string, string>;
}

/**
 * The id (32 hex) of the active trace, to store with an answer and score it later. `undefined`
 * outside a trace, and in a trace that is sampled out (it is not exported).
 */
export function currentTraceId(): string | undefined {
  const active = trace.getActiveSpan()?.spanContext();
  if (active === undefined || !isSpanContextValid(active)) return undefined;
  return (active.traceFlags & TraceFlags.SAMPLED) === 0 ? undefined : active.traceId;
}

/**
 * Add the `gen_ai.evaluation.result` event to the active span. Without a recording span, or with a
 * `name` or `value` that is not valid, nothing is written and one diagnostic warning is logged.
 */
export function recordEvaluation(name: string, value: number, explanation?: string): void {
  const span = trace.getActiveSpan();
  if (span === undefined || !span.isRecording()) {
    warnOnce(
      "evaluation:no-span",
      "ctxflow: recordEvaluation wrote nothing because there is no recording span",
    );
    return;
  }
  if (typeof name !== "string" || name === "" || !Number.isFinite(value)) {
    diag.warn("ctxflow: recordEvaluation needs a name and a finite number; nothing written");
    return;
  }
  span.addEvent(GEN_AI_EVALUATION_EVENT, {
    [GEN_AI_EVALUATION_NAME]: name,
    [GEN_AI_EVALUATION_SCORE_VALUE]: value,
    ...(typeof explanation === "string" && explanation !== ""
      ? { [GEN_AI_EVALUATION_EXPLANATION]: explanation }
      : {}),
  });
}

function notSent(reason: string): void {
  warnVisible(`ctxflow: score not sent: ${reason}`);
}

/** The wire form of one score (arguments are checked: callers may be untyped JavaScript). */
function scoreEntry(
  traceId: unknown,
  name: unknown,
  value: unknown,
  options: ScoreOptions,
): Record<string, string | number | boolean> {
  if (typeof traceId !== "string" || !TRACE_ID.test(traceId)) {
    throw new Invalid("traceId must be 32 hex characters");
  }
  if (typeof name !== "string" || name === "") throw new Invalid("name must be non-empty text");
  const source: unknown = options.source === undefined ? "end_user" : options.source;
  if (source !== "end_user" && source !== "api") {
    throw new Invalid("source must be end_user or api");
  }
  const entry: Record<string, string | number | boolean> = {
    traceId: traceId.toLowerCase(),
    field: name,
  };
  if (typeof value === "boolean") entry["like"] = value;
  else if (typeof value === "number" && value >= 0 && value <= 1) entry["number"] = value;
  else if (typeof value === "string") entry["text"] = value;
  else throw new Invalid("value must be a number from 0 to 1, a boolean or text");
  const spanId: unknown = options.spanId;
  if (spanId !== undefined && spanId !== null && spanId !== "") {
    if (typeof spanId !== "string" || !SPAN_ID.test(spanId)) {
      throw new Invalid("spanId must be 16 hex characters");
    }
    entry["spanId"] = spanId.toLowerCase();
  }
  for (const key of ["itemRef", "comment", "author"] as const) {
    const optional: unknown = options[key];
    if (optional === undefined || optional === null || optional === "") continue;
    if (typeof optional !== "string") throw new Invalid(`${key} must be text`);
    entry[key] = optional;
  }
  if ("itemRef" in entry && !("spanId" in entry)) throw new Invalid("itemRef needs spanId");
  entry["source"] = source;
  return entry;
}

/** `k=v,k2=v2`, URL-encoded, as `OTEL_EXPORTER_OTLP_HEADERS`; names are lowercased. */
function parseHeaders(raw: string | undefined): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const item of (raw ?? "").split(",")) {
    const at = item.indexOf("=");
    if (at < 0) continue;
    try {
      const name = pyTrim(decodeURIComponent(item.slice(0, at))).toLowerCase();
      if (name !== "") headers[name] = pyTrim(decodeURIComponent(item.slice(at + 1)));
    } catch {
      continue; // a broken escape: the exporter leaves the entry out too
    }
  }
  return headers;
}

/** The scores URL and headers, from the settings of the trace exporter; `undefined` if not set. */
function target(env: Env): Target | undefined {
  const specific = pyTrim(env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] ?? "");
  const base = pyTrim(env["OTEL_EXPORTER_OTLP_ENDPOINT"] ?? "");
  if (specific === "" && base === "") return undefined;
  const endpoint = specific === "" ? base : specific;
  const url = URL.canParse(endpoint) ? new URL(endpoint) : undefined;
  if (url === undefined || (url.protocol !== "http:" && url.protocol !== "https:")) {
    throw new Invalid("the exporter endpoint is not an http(s) URL");
  }
  const path = url.pathname.replace(/\/$/, "");
  let prefix = path;
  if (specific !== "") {
    prefix = path.endsWith("/v1/traces") ? path.slice(0, -"/v1/traces".length) : "";
  }
  url.pathname = `${prefix}/v1/scores`;
  url.search = "";
  url.hash = "";
  url.username = "";
  url.password = "";
  return {
    url,
    headers: {
      ...parseHeaders(env["OTEL_EXPORTER_OTLP_HEADERS"]),
      ...parseHeaders(env["OTEL_EXPORTER_OTLP_TRACES_HEADERS"]),
    },
  };
}

/** The TLS files of the exporter (`*_CERTIFICATE`, `*_CLIENT_CERTIFICATE`, `*_CLIENT_KEY`). */
function tlsFiles(env: Env): { ca?: Buffer; cert?: Buffer; key?: Buffer } {
  const read = (name: string): Buffer | undefined => {
    const path = pyTrim(
      env[`OTEL_EXPORTER_OTLP_TRACES_${name}`] ?? env[`OTEL_EXPORTER_OTLP_${name}`] ?? "",
    );
    return path === "" ? undefined : readFileSync(path);
  };
  const ca = read("CERTIFICATE");
  const cert = read("CLIENT_CERTIFICATE");
  const key = read("CLIENT_KEY");
  return { ...(ca && { ca }), ...(cert && { cert }), ...(key && { key }) };
}

interface Answer {
  status: number;
  retryAfter: string | undefined;
  body: string;
}

/** One POST; redirects are not followed, so the key never reaches another host. */
function post({ url, headers }: Target, body: string): Promise<Answer> {
  const options: RequestOptions = {
    method: "POST",
    headers: {
      "user-agent": `ctxflow-otel-js/${VERSION}`,
      ...headers,
      "content-type": "application/json",
      "content-length": Buffer.byteLength(body),
    },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  };
  return new Promise((resolve, reject) => {
    const onResponse = (response: IncomingMessage): void => {
      const chunks: Buffer[] = [];
      let size = 0;
      response.on("data", (chunk: Buffer) => {
        if (size < BODY_LIMIT) chunks.push(chunk);
        size += chunk.length;
      });
      response.on("error", reject);
      response.on("end", () => {
        resolve({
          status: response.statusCode ?? 0,
          retryAfter: response.headers["retry-after"],
          body: Buffer.concat(chunks).toString("utf8"),
        });
      });
    };
    const request =
      url.protocol === "https:"
        ? httpsRequest(url, { ...options, ...tlsFiles(process.env) }, onResponse)
        : httpRequest(url, options, onResponse);
    request.on("error", reject);
    request.end(body);
  });
}

function jsonObject(body: string): object {
  try {
    const parsed: unknown = JSON.parse(body);
    return typeof parsed === "object" && parsed !== null ? parsed : {};
  } catch {
    return {};
  }
}

/** The status and the error code if it is a number: nothing else of the answer is logged. */
function httpFailure({ status, body }: Answer): string {
  const answer = jsonObject(body);
  const code = "code" in answer ? answer.code : undefined;
  const numbered =
    typeof code === "number" && Number.isInteger(code) && code >= 0 && code < CODE_LIMIT;
  const hint =
    status === 404
      ? ": check that the endpoint is a ctxflow server that accepts scores, not a collector"
      : "";
  return `the server answered ${String(status)}${numbered ? ` (code ${String(code)})` : ""}${hint}`;
}

/**
 * `reason` from the server without the secrets, printable and short. It is withheld whole if a
 * piece of a secret is still in it (a cut or recased echo).
 */
function safeReason(reason: string, secrets: readonly string[]): string {
  let clean = reason;
  for (const secret of [...secrets].sort((a, b) => b.length - a.length)) {
    clean = clean.replaceAll(secret, "***");
  }
  const shown = clean.slice(0, REASON_LIMIT).replace(/\p{Cc}/gu, " ");
  const lowered = shown.toLowerCase();
  const folded = secrets.map((secret) => secret.toLowerCase());
  for (let at = 0; at + FRAGMENT <= lowered.length; at += 1) {
    const piece = lowered.slice(at, at + FRAGMENT);
    if (folded.some((secret) => secret.includes(piece))) return "reason withheld";
  }
  return shown;
}

/** Warn about an answer that does not say the score was accepted. */
function readAnswer({ status, body }: Answer, secrets: readonly string[]): void {
  const answer = jsonObject(body);
  if (status !== 200 || !("accepted" in answer)) {
    notSent(`unexpected answer from the server (${String(status)})`);
    return;
  }
  const errors: unknown = "errors" in answer ? answer.errors : [];
  const first: unknown = Array.isArray(errors) ? errors[0] : undefined;
  if (first === undefined) return;
  const reason =
    typeof first === "object" &&
    first !== null &&
    "reason" in first &&
    typeof first.reason === "string"
      ? safeReason(first.reason, secrets)
      : "no reason given";
  warnVisible(`ctxflow: score rejected: ${reason}`);
}

/** POST with one retry on a 503 or a connection fault. */
async function send(to: Target, body: string, secrets: readonly string[]): Promise<void> {
  let failure = "";
  for (let attempt = 1; attempt <= ATTEMPTS; attempt += 1) {
    let delay = RETRY_DELAY_MS;
    try {
      // The call is not traced, so an HTTP instrumentation adds no span for it.
      const answer = await context.with(context.active().setValue(SUPPRESS_TRACING, true), () =>
        post(to, body),
      );
      if (answer.status === 200 || (answer.status > 200 && answer.status < 300)) {
        readAnswer(answer, secrets);
        return;
      }
      failure = httpFailure(answer);
      if (answer.status !== 503) break;
      const after = Number(answer.retryAfter ?? "");
      if (answer.retryAfter !== undefined && Number.isInteger(after) && after >= 0) {
        delay = Math.min(after * 1000, MAX_RETRY_DELAY_MS);
      }
    } catch (error) {
      const name = error instanceof Error ? error.name : "Error";
      if (name === "AbortError" || name === "TimeoutError") {
        failure = "timed out";
        break;
      }
      const code =
        error instanceof Error && "code" in error && typeof error.code === "string"
          ? error.code
          : name;
      failure = `connection failed (${code})`;
      if (!RETRIED.has(code)) break;
    }
    if (attempt < ATTEMPTS) await sleep(delay);
  }
  notSent(failure);
}

/**
 * Send one score of a trace to ctxflow, for example the feedback of an end user. `value` chooses
 * the kind: a number from 0 to 1, a boolean (like or dislike) or a text. `name` is the field it
 * fills. It works in any process that has the exporter variables (`OTEL_EXPORTER_OTLP_*`);
 * `init()` is not needed. The promise never rejects: a problem is one warning, without the key or
 * the text of the score. Await it only where the process could end first (a serverless function).
 */
export async function score(
  traceId: string | undefined,
  name: string,
  value: number | boolean | string,
  options: ScoreOptions = {},
): Promise<void> {
  try {
    if (pyTrim(process.env["OTEL_SDK_DISABLED"] ?? "").toLowerCase() === "true") {
      notSent("OTEL_SDK_DISABLED is set");
      return;
    }
    const given: unknown = options;
    if (typeof given !== "object" || given === null) {
      notSent("options must be an object");
      return;
    }
    const entry = scoreEntry(traceId, name, value, options);
    const to = target(process.env);
    if (to === undefined) {
      notSent("OTEL_EXPORTER_OTLP_ENDPOINT is not set");
      return;
    }
    const keys = Object.values(to.headers).flatMap((key) => [key, key.split(/\s+/).at(-1)]);
    const secrets = [...keys, entry["text"], entry["comment"]].filter(
      (secret): secret is string => typeof secret === "string" && secret !== "",
    );
    await send(to, JSON.stringify({ scores: [entry] }), secrets);
  } catch (error) {
    // Never the message of an unknown error: it can hold the URL or a header.
    notSent(
      error instanceof Invalid ? error.message : error instanceof Error ? error.name : "Error",
    );
  }
}
