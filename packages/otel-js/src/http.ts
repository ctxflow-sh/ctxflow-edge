/** One bounded GET to a ctxflow endpoint, and where it goes: the variables of the OTLP exporter. */
import { readFileSync } from "node:fs";
import { request as httpRequest, type ClientRequest, type IncomingMessage } from "node:http";
import { request as httpsRequest } from "node:https";
import { warnOnce } from "./active-span.js";
import { pyTrim, type Env } from "./config.js";

const TRACES_PATH = "v1/traces";
const DEFAULT_ENDPOINT = "http://localhost:4318/";
// A timer that fires this much after its time: the process was frozen or its event loop blocked.
const LATE_MS = 500;

/** TLS files of a request, read as the OTLP exporter reads them. */
export interface Tls {
  readonly ca?: Buffer;
  readonly cert?: Buffer;
  readonly key?: Buffer;
}

/** Where a request goes: its URL (`undefined` when there is none), `Authorization` and TLS files. */
export interface Target {
  readonly url: URL | undefined;
  readonly authorization: string;
  readonly tls: () => Tls;
}

function parsedUrl(url: string): URL | undefined {
  try {
    return new URL(url);
  } catch {
    return undefined;
  }
}

/** Percent-decode the valid escapes of `text`; anything else stays as it is. */
function unquote(text: string): string {
  return text.replace(/(?:%[0-9a-fA-F]{2})+/g, (escapes) => {
    try {
      return decodeURIComponent(escapes);
    } catch {
      return escapes;
    }
  });
}

/**
 * `Authorization` as the OTLP exporter sends it with these header lists (URL-encoded `k=v,k2=v2`,
 * the generic one first): per name, a later list wins; an empty value counts as absent.
 */
function authorizationOf(...lists: string[]): string {
  let found = "";
  for (const entry of lists.flatMap((list) => list.split(","))) {
    const at = entry.indexOf("=");
    if (at < 0 || pyTrim(unquote(entry.slice(0, at))).toLowerCase() !== "authorization") continue;
    found = pyTrim(unquote(entry.slice(at + 1))) || found;
  }
  return found;
}

/** The TLS files of the exporter. As it does, warn about one that cannot be read and go on. */
function tlsFiles(env: Env): Tls {
  const read = (name: string): Buffer | undefined => {
    const path =
      pyTrim(env[`OTEL_EXPORTER_OTLP_TRACES_${name}`] ?? "") ||
      pyTrim(env[`OTEL_EXPORTER_OTLP_${name}`] ?? "");
    if (path === "") return undefined;
    try {
      return readFileSync(path);
    } catch {
      warnOnce(
        `tls:${name}`,
        `ctxflow: the file of OTEL_EXPORTER_OTLP_${name} (or its TRACES variable) cannot be read; prompts are downloaded without it.`,
      );
      return undefined;
    }
  };
  const ca = read("CERTIFICATE");
  const cert = read("CLIENT_CERTIFICATE");
  const key = read("CLIENT_KEY");
  return { ...(ca && { ca }), ...(cert && { cert }), ...(key && { key }) };
}

/**
 * The target of `GET <core>/<path>`: `CTXFLOW_CORE_ENDPOINT` with `CTXFLOW_API_KEY` when both are
 * set, else the sibling of an OTLP traces URL that ends in `/v1/traces`, with its `Authorization`.
 */
export function coreTarget(env: Env, path: string): Target {
  const endpoint = pyTrim(env["CTXFLOW_CORE_ENDPOINT"] ?? "");
  const apiKey = pyTrim(env["CTXFLOW_API_KEY"] ?? "");
  if (endpoint !== "" && apiKey !== "") {
    const url = parsedUrl(endpoint);
    if (url !== undefined) url.pathname = `${url.pathname.replace(/\/+$/, "")}/${path}`;
    return { url, authorization: `Bearer ${apiKey}`, tls: () => ({}) };
  }
  let traces = pyTrim(env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] ?? "");
  if (traces === "") {
    const base = pyTrim(env["OTEL_EXPORTER_OTLP_ENDPOINT"] ?? "") || DEFAULT_ENDPOINT;
    traces = (base.endsWith("/") ? base : `${base}/`) + TRACES_PATH;
  }
  let url = parsedUrl(traces);
  const trimmed = url?.pathname.replace(/\/+$/, "");
  if (url !== undefined && trimmed?.endsWith(`/${TRACES_PATH}`) === true) {
    url.pathname = trimmed.slice(0, -TRACES_PATH.length) + path;
    url.search = "";
    url.hash = "";
  } else {
    url = undefined;
  }
  const authorization = authorizationOf(
    env["OTEL_EXPORTER_OTLP_HEADERS"] ?? "",
    env["OTEL_EXPORTER_OTLP_TRACES_HEADERS"] ?? "",
  );
  const secure = url?.protocol === "https:";
  return { url, authorization, tls: () => (secure ? tlsFiles(env) : {}) };
}

/** What a server answered; `body` is read for a 200 only. */
export interface Reply {
  readonly status: number;
  readonly body: Buffer;
  readonly etag: string | undefined;
}

export interface GetOptions {
  readonly headers: Record<string, string>;
  readonly tls: Tls;
  /** For the whole request, DNS and a slow body included. */
  readonly timeoutMs: number;
  /** Bytes of the body; a longer one is an error. */
  readonly limit: number;
  /** Nobody waits for the answer: the request must not keep the process alive. */
  readonly background: boolean;
}

/** A request that gave no usable reply; the message is fixed text and never holds a header. */
export class RequestError extends Error {}

/** The time of a request passed while the process could not run: it says nothing of the server. */
export class LateTimeoutError extends RequestError {}

/**
 * Let the process exit while `request` goes on. With more than one address each attempt has a new
 * handle, and unref of the socket holds only for the current one.
 */
function unrefSocket(request: ClientRequest): void {
  request.once("socket", (socket) => {
    const unref = (): void => void socket.unref();
    unref();
    socket.on("connectionAttempt", unref);
    socket.once("connect", unref);
  });
}

/**
 * One GET on its own connection, which is closed when this settles. A redirect is never followed:
 * the key must not reach another host. Rejects with `RequestError` or the error of Node.js.
 */
export function get(url: URL, options: GetOptions): Promise<Reply> {
  return new Promise((resolve, reject) => {
    const send = url.protocol === "https:" ? httpsRequest : httpRequest;
    const request = send(url, {
      method: "GET",
      agent: false,
      headers: options.headers,
      ...options.tls,
      rejectUnauthorized: true,
    });
    let settled = false;
    let response: IncomingMessage | undefined;
    const settle = (outcome: Reply | Error): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      request.destroy();
      if (outcome instanceof Error) reject(outcome);
      else resolve(outcome);
    };
    const [startedS, startedNs] = process.hrtime();
    const timer = setTimeout(() => {
      const [seconds, nanoseconds] = process.hrtime([startedS, startedNs]);
      const late = seconds * 1e3 + nanoseconds / 1e6 - options.timeoutMs > LATE_MS;
      settle(late ? new LateTimeoutError("timed out") : new RequestError("timed out"));
    }, options.timeoutMs);
    if (options.background) {
      timer.unref();
      unrefSocket(request);
    }
    request.on("error", settle);
    request.once("close", () => {
      if (response === undefined) settle(new RequestError("no answer"));
    });
    request.once("response", (answer) => {
      response = answer;
      const status = answer.statusCode ?? 0;
      const etag = answer.headers.etag;
      const chunks: Buffer[] = [];
      let length = 0;
      answer.on("error", settle);
      if (status !== 200) {
        settle({ status, etag, body: Buffer.alloc(0) });
        return;
      }
      answer.on("data", (chunk: Buffer) => {
        length += chunk.length;
        if (length > options.limit) {
          settle(new RequestError("invalid answer: the body is too large"));
        } else {
          chunks.push(chunk);
        }
      });
      answer.once("close", () => {
        if (answer.complete) settle({ status, etag, body: Buffer.concat(chunks) });
        else settle(new RequestError("connection reset"));
      });
    });
    request.end();
  });
}
