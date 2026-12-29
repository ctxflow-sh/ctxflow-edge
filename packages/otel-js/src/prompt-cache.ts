/**
 * The prompts downloaded from ctxflow, one copy per name and process. A fresh copy makes no
 * request. An older one is served at once and downloaded again in the background, only because the
 * application asked for it. With no copy, the callers wait for the one download of the name. A
 * download runs with no context of the application and never rejects.
 */
import { context, createContextKey, diag, ROOT_CONTEXT } from "@opentelemetry/api";
import { coreTarget, get, LateTimeoutError, RequestError } from "./http.js";
import { VERSION } from "./version.js";

const FRESH_MS = 60_000;
const TIMEOUT_MS = 2_000; // of a download, in total
const FIRST_RETRY_MS = 10_000; // after a failed download with no copy
const REFRESH_RETRY_MS = 60_000; // after a failed download with a copy
const BODY_LIMIT = 16 * 1024 * 1024; // over 10 variants of 100,000 characters, all escaped
const MAX_NAMES = 1_000; // kept in memory; the one used longest ago leaves first
const MAX_VERSION = 2 ** 31 - 1;
const TOTAL_WEIGHT = 100;
const PROMPTS_PATH = "v1/prompts/";
/** The key `@opentelemetry/core` reads to make no span and inject no header. */
const SUPPRESS_TRACING_KEY = createContextKey("OpenTelemetry SDK Context Key SUPPRESS_TRACING");
const HTTP_CAUSES: ReadonlyMap<number, string> = new Map([
  [401, "HTTP 401 (the key was not accepted)"],
  [
    404,
    "HTTP 404 (nothing with this name is published for the key, or the server does not support prompt download)",
  ],
]);
const ERROR_CAUSES: ReadonlyMap<string, string> = new Map([
  ["ENOTFOUND", "host not found"],
  ["EAI_AGAIN", "host not found"],
  ["ECONNREFUSED", "connection refused"],
  ["ECONNRESET", "connection reset"],
  ["DEPTH_ZERO_SELF_SIGNED_CERT", "TLS certificate not trusted"],
  ["SELF_SIGNED_CERT_IN_CHAIN", "TLS certificate not trusted"],
  ["UNABLE_TO_VERIFY_LEAF_SIGNATURE", "TLS certificate not trusted"],
  ["UNABLE_TO_GET_ISSUER_CERT_LOCALLY", "TLS certificate not trusted"],
  ["CERT_HAS_EXPIRED", "TLS certificate not trusted"],
  ["ERR_TLS_CERT_ALTNAME_INVALID", "TLS certificate not trusted"],
  ["ERR_INVALID_PROTOCOL", "invalid URL"],
  ["ERR_INVALID_CHAR", "invalid URL or header"],
]);

/** One published version of a prompt and its share of the traffic. */
export interface Variant {
  readonly version: number;
  readonly weight: number;
  readonly text: string;
}

/** What the server has live for a prompt; the variants are in ascending version. */
export interface Answer {
  readonly seed: string;
  readonly variants: readonly Variant[];
  readonly etag: string | undefined;
}

/** The copy of a prompt or, without one, why there is none. */
export type Found = { readonly answer: Answer } | { readonly cause: string };

interface State {
  answer: Answer | undefined;
  fetchedAt: number;
  retryAt: number; // no download before this time
  pending: Promise<void> | undefined;
  forgiven: boolean; // a late timeout was forgiven since the last good download
  cause: string; // of the last failed download
  readonly warned: Set<string>; // causes already logged
}

function invalidAnswer(): RequestError {
  return new RequestError("invalid answer");
}

function integer(value: unknown, maximum: number): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > maximum) {
    throw invalidAnswer();
  }
  return value;
}

function variant(value: unknown): Variant {
  if (
    typeof value !== "object" ||
    value === null ||
    !("version" in value && "weight" in value && "text" in value) ||
    typeof value.text !== "string"
  ) {
    throw invalidAnswer();
  }
  return {
    version: integer(value.version, MAX_VERSION),
    weight: integer(value.weight, TOTAL_WEIGHT),
    text: value.text,
  };
}

/** The `Answer` of a download body; throws when it is not one that can be used. */
function parseAnswer(body: Buffer, etag: string | undefined): Answer {
  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(body));
  } catch {
    throw invalidAnswer();
  }
  if (
    typeof parsed !== "object" ||
    parsed === null ||
    !("seed" in parsed && "variants" in parsed) ||
    typeof parsed.seed !== "string" ||
    !Array.isArray(parsed.variants)
  ) {
    throw invalidAnswer();
  }
  const variants = parsed.variants.map(variant).sort((a, b) => a.version - b.version);
  const total = variants.reduce((sum, { weight }) => sum + weight, 0);
  if (
    new Set(variants.map(({ version }) => version)).size !== variants.length ||
    total !== TOTAL_WEIGHT
  ) {
    throw invalidAnswer();
  }
  return { seed: parsed.seed, variants, etag };
}

/** A fixed description of a failed request: never its message, which can hold a header value. */
function causeOf(error: unknown): string {
  if (error instanceof RequestError) return error.message;
  if (!(error instanceof Error)) return "request failed";
  const code = "code" in error && typeof error.code === "string" ? error.code : error.name;
  return ERROR_CAUSES.get(code) ?? code;
}

/** The live answer of `name` (`copy` itself if it has not changed); rejects when there is none. */
async function download(name: string, copy: Answer | undefined): Promise<Answer> {
  const env = process.env;
  const { url, authorization, tls } = coreTarget(env, PROMPTS_PATH + name);
  if (url === undefined || authorization === "") {
    throw new RequestError(
      "not configured: set CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY, or an OTLP traces " +
        "endpoint ending in /v1/traces with its Authorization header",
    );
  }
  const reply = await get(url, {
    headers: {
      authorization,
      accept: "application/json",
      "user-agent": `ctxflow-otel-js/${VERSION}`,
      ...(copy?.etag === undefined ? {} : { "if-none-match": copy.etag }),
    },
    tls: tls(),
    timeoutMs: TIMEOUT_MS,
    limit: BODY_LIMIT,
    background: copy !== undefined,
  });
  if (reply.status === 304 && copy !== undefined) return copy;
  if (reply.status !== 200) {
    throw new RequestError(HTTP_CAUSES.get(reply.status) ?? `HTTP ${String(reply.status)}`);
  }
  return parseAnswer(reply.body, reply.etag);
}

const states = new Map<string, State>(); // the last used at the end

/** The state of `name`, now the last used. */
function stateOf(name: string): State {
  let state = states.get(name);
  if (state === undefined) {
    state = {
      answer: undefined,
      fetchedAt: 0,
      retryAt: 0,
      pending: undefined,
      forgiven: false,
      cause: "",
      warned: new Set(),
    };
    const oldest = states.size < MAX_NAMES ? undefined : states.keys().next().value;
    if (oldest !== undefined) states.delete(oldest);
  } else {
    states.delete(name);
  }
  states.set(name, state);
  return state;
}

function fail(name: string, state: State, cause: string): void {
  state.cause = cause;
  const wait = state.answer === undefined ? FIRST_RETRY_MS : REFRESH_RETRY_MS;
  state.retryAt = performance.now() + wait;
  if (state.warned.has(cause)) return;
  state.warned.add(cause);
  const using = state.answer === undefined ? "the fallback, if any" : "the last copy";
  try {
    diag.warn(`ctxflow: download of prompt "${name}" failed: ${cause}. Using ${using}.`);
  } catch {
    // A logger of the application that throws must not become an unhandled rejection.
  }
}

/** Download `name` into `state`, outside the context of the application and without tracing. */
function refresh(name: string, state: State): Promise<void> {
  const untraced = ROOT_CONTEXT.setValue(SUPPRESS_TRACING_KEY, true);
  return context.with(untraced, async () => {
    try {
      state.answer = await download(name, state.answer);
      state.fetchedAt = performance.now();
      state.retryAt = 0;
      state.forgiven = false;
    } catch (error) {
      // A refresh cut by a pause of the process is tried again by the next block. A busy process
      // gives the same signal, so it is once in a row and never for a first download.
      if (error instanceof LateTimeoutError && state.answer !== undefined && !state.forgiven) {
        state.forgiven = true;
      } else {
        fail(name, state, causeOf(error));
      }
    } finally {
      state.pending = undefined;
    }
  });
}

/**
 * The prompt `name`. Starts the download it needs now, if any, and waits for it only when there is
 * no copy: 2 seconds at most.
 */
export async function findPrompt(name: string): Promise<Found> {
  const state = stateOf(name);
  const now = performance.now();
  const stale = state.answer === undefined || now - state.fetchedAt >= FRESH_MS;
  if (stale && state.pending === undefined && now >= state.retryAt) {
    state.pending = refresh(name, state);
  }
  if (state.answer === undefined) await state.pending;
  return state.answer === undefined ? { cause: state.cause } : { answer: state.answer };
}
