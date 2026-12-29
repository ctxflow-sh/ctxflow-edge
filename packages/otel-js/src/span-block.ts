/** Run a block inside a span that ends when the block is done, also when it returns a promise. */
import {
  SpanStatusCode,
  context,
  trace,
  type Attributes,
  type Context,
  type Span,
} from "@opentelemetry/api";

/**
 * Record `error` as an `exception` event and set ERROR. `recordException` takes no attributes, so
 * with `eventAttributes` the event is written with `addEvent`, with the attributes the OpenTelemetry
 * SDK gives it (type, message, stack trace) plus `eventAttributes`.
 */
function markError(span: Span, error: unknown, eventAttributes?: Attributes): void {
  if (eventAttributes === undefined) {
    span.recordException(error instanceof Error ? error : String(error));
  } else {
    const attributes: Attributes = { ...eventAttributes };
    // The rule of OpenTelemetry's `recordException`: `code` before `name`, and no empty value.
    if (typeof error === "string") {
      if (error !== "") attributes["exception.message"] = error;
    } else if (error instanceof Error) {
      const code = (error as Error & { code?: string | number }).code;
      const type = code !== undefined && code !== "" ? String(code) : error.name;
      if (type !== "") attributes["exception.type"] = type;
      if (error.message !== "") attributes["exception.message"] = error.message;
      if (error.stack !== undefined && error.stack !== "") {
        attributes["exception.stacktrace"] = error.stack;
      }
    } else if (String(error) !== "") {
      attributes["exception.message"] = String(error);
    }
    span.addEvent("exception", attributes);
  }
  span.setStatus({
    code: SpanStatusCode.ERROR,
    message: error instanceof Error ? error.message : String(error),
  });
}

/** The class name of a thrown Error; `_OTHER` for anything else (OpenTelemetry `error.type`). */
function errorType(error: unknown): string {
  return error instanceof Error && error.constructor.name !== ""
    ? error.constructor.name
    : "_OTHER";
}

export function setErrorType(span: Span, error: unknown): void {
  span.setAttribute("error.type", errorType(error));
}

/**
 * Run `fn` in `ctx`, which opens no span. An error (a throw or a rejection) is recorded on the span
 * that was active when the call started, if it is recording (exception event, ERROR status), and
 * rethrown unchanged. With no active span nothing is recorded. `eventAttributes` go on the exception
 * event only, not on the span. `done` runs once the block is over (when its promise settles, if
 * it returns one).
 */
export function runMarked<T>(
  ctx: Context,
  fn: () => T,
  eventAttributes?: Attributes,
  done?: () => void,
): T {
  const outer = trace.getActiveSpan();
  const record = (error: unknown): void => {
    if (outer?.isRecording() === true) markError(outer, error, eventAttributes);
  };
  let result: T;
  try {
    result = context.with(ctx, fn);
  } catch (error) {
    record(error);
    done?.();
    throw error;
  }
  if (typeof result === "object" && result !== null && "then" in result) {
    const { then } = result;
    if (typeof then === "function") {
      return (then as PromiseLike<unknown>["then"]).call(
        result,
        (value: unknown) => {
          done?.();
          return value;
        },
        (error: unknown) => {
          record(error);
          done?.();
          throw error;
        },
      ) as T;
    }
  }
  done?.();
  return result;
}

/**
 * Run `block(span)`; the span ends when it returns, or, if it returns a promise, when that promise
 * settles. An error (a throw or a rejection) marks the span as an error and is rethrown unchanged.
 * `beforeEnd` runs first, once the block is done (it is told whether the block failed), and the
 * span ends even if it throws. `onError`
 * adds attributes to the span of a failed block, before it ends.
 */
export function runInSpan<T>(
  span: Span,
  block: (span: Span) => Promise<T>,
  beforeEnd?: (failed: boolean) => void,
  onError?: (span: Span, error: unknown) => void,
): Promise<T>;
export function runInSpan<T>(
  span: Span,
  block: (span: Span) => T,
  beforeEnd?: (failed: boolean) => void,
  onError?: (span: Span, error: unknown) => void,
): T;
export function runInSpan(
  span: Span,
  block: (span: Span) => unknown,
  beforeEnd?: (failed: boolean) => void,
  onError?: (span: Span, error: unknown) => void,
): unknown {
  let done = false;
  const finish = (failure?: { error: unknown }): void => {
    if (done) return;
    done = true;
    try {
      beforeEnd?.(failure !== undefined);
    } finally {
      if (failure !== undefined) {
        try {
          onError?.(span, failure.error);
        } finally {
          markError(span, failure.error);
          span.end();
        }
      } else {
        span.end();
      }
    }
  };
  let result: unknown;
  let then: unknown;
  try {
    result = block(span);
    if ((typeof result === "object" || typeof result === "function") && result !== null) {
      then = (result as { then?: unknown }).then;
    }
  } catch (error) {
    finish({ error });
    throw error;
  }
  if (typeof then !== "function") {
    finish();
    return result;
  }
  try {
    return (then as PromiseLike<unknown>["then"]).call(
      result,
      (value: unknown) => {
        finish();
        return value;
      },
      (error: unknown) => {
        finish({ error });
        throw error;
      },
    );
  } catch (error) {
    // `then` itself threw: the block did not settle through its callbacks.
    finish({ error });
    throw error;
  }
}
