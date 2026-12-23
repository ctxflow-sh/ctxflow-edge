/** Write attributes on the active span, with one diagnostic per helper when there is none to write on. */
import {
  diag,
  isSpanContextValid,
  trace,
  type AnyValue,
  type Attributes,
  type Span,
} from "@opentelemetry/api";

const warned = new Set<string>();
const onceWarned = new Set<string>();
const owners = new Map<string, WeakMap<Span, string>>();

/**
 * Set `attributes` on the active span. With no active span, or one that is not recording (for
 * example after `span.end()`), nothing is written and `diag.warn` says so once per `helper`.
 */
export function setOnActiveSpan(helper: string, attributes: Record<string, AnyValue>): void {
  const span = trace.getActiveSpan();
  if (span === undefined || !span.isRecording()) {
    if (!warned.has(helper)) {
      warned.add(helper);
      const why =
        span === undefined
          ? "there is no active span"
          : "the active span is not recording (it ended or was sampled out)";
      diag.warn(
        `ctxflow: ${helper} wrote nothing because ${why}. Call it inside the tool's execution, before the span ends.`,
      );
    }
    return;
  }
  span.setAttributes(attributes);
}

/**
 * Write `attributes` on the active span if it records and no other set of `kind` owns it. First
 * mark wins: nothing is written when `enclosing` (the id of the block around the call) is another
 * id, or when this function already marked the span for another `owner` of the same `kind`. The
 * same `owner` writes again. Returns whether a span was active (it may be one that does not
 * record, for example sampled out), written or not.
 */
export function markActiveSpan(
  kind: string,
  owner: string,
  attributes: Attributes,
  enclosing: string | undefined,
): boolean {
  const span = trace.getActiveSpan();
  if (span === undefined || !isSpanContextValid(span.spanContext())) return false;
  if (!span.isRecording()) return true;
  let marked = owners.get(kind);
  if (marked === undefined) {
    marked = new WeakMap<Span, string>();
    owners.set(kind, marked);
  }
  if ((enclosing === undefined || enclosing === owner) && (marked.get(span) ?? owner) === owner) {
    marked.set(span, owner);
    span.setAttributes(attributes);
  }
  return true;
}

/** True when a diagnostics logger is set (by the app, `init()` or `OTEL_LOG_LEVEL`). */
export function hasDiagLogger(): boolean {
  return apiGlobal("diag") !== undefined;
}

/** An entry of the API global, where `@opentelemetry/api` keeps what was registered. */
export function apiGlobal(key: string): unknown {
  const api: unknown = Reflect.get(globalThis, Symbol.for("opentelemetry.js.api.1"));
  return typeof api === "object" && api !== null ? Reflect.get(api, key) : undefined;
}

/** `diag.warn`, or `console.warn` while no diagnostics logger is set: once, never both. */
export function warnVisible(message: string): void {
  if (hasDiagLogger()) diag.warn(message);
  else console.warn(message);
}

/** One `diag.warn` per `key` and process. */
export function warnOnce(key: string, message: string): void {
  if (onceWarned.has(key)) return;
  onceWarned.add(key);
  diag.warn(message);
}

/** One `diag.warn` per `helper` and process: its block marked no span. */
export function warnUnmarked(helper: string): void {
  warnOnce(
    `unmarked:${helper}`,
    `ctxflow: ${helper} marked no span: no span was active when it started and none started inside it. Call it where a span is active, or open a span inside the block.`,
  );
}

/** Internal, for tests: forget which once-only warnings were logged (each is once per process). */
export function _resetOnceWarnings(): void {
  onceWarned.clear();
}
