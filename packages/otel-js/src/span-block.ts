/** Run a block inside a span that ends when the block is done, also when it returns a promise. */
import { SpanStatusCode, context, trace, type Context, type Span } from "@opentelemetry/api";

function markError(span: Span, error: unknown): void {
  span.recordException(error instanceof Error ? error : String(error));
  span.setStatus({
    code: SpanStatusCode.ERROR,
    message: error instanceof Error ? error.message : String(error),
  });
}

/**
 * Run `fn` in `ctx`, which opens no span. An error (a throw or a rejection) is recorded on the span
 * that was active when the call started, if it is recording (exception event, ERROR status), and
 * rethrown unchanged. With no active span nothing is recorded.
 */
export function runMarked<T>(ctx: Context, fn: () => T): T {
  const outer = trace.getActiveSpan();
  const record = (error: unknown): void => {
    if (outer?.isRecording() === true) markError(outer, error);
  };
  let result: T;
  try {
    result = context.with(ctx, fn);
  } catch (error) {
    record(error);
    throw error;
  }
  if (typeof result === "object" && result !== null && "then" in result) {
    const { then } = result;
    if (typeof then === "function") {
      return (then as PromiseLike<unknown>["then"]).call(
        result,
        (value: unknown) => value,
        (error: unknown) => {
          record(error);
          throw error;
        },
      ) as T;
    }
  }
  return result;
}

/**
 * Run `block(span)`; the span ends when it returns, or, if it returns a promise, when that promise
 * settles. An error (a throw or a rejection) marks the span as an error and is rethrown unchanged.
 * `beforeEnd` runs first, once the block is done, and the span ends even if it throws. `onError`
 * adds attributes to the span of a failed block, before it ends.
 */
export function runInSpan<T>(
  span: Span,
  block: (span: Span) => Promise<T>,
  beforeEnd?: () => void,
  onError?: (span: Span, error: unknown) => void,
): Promise<T>;
export function runInSpan<T>(
  span: Span,
  block: (span: Span) => T,
  beforeEnd?: () => void,
  onError?: (span: Span, error: unknown) => void,
): T;
export function runInSpan(
  span: Span,
  block: (span: Span) => unknown,
  beforeEnd?: () => void,
  onError?: (span: Span, error: unknown) => void,
): unknown {
  let done = false;
  const finish = (failure?: { error: unknown }): void => {
    if (done) return;
    done = true;
    try {
      beforeEnd?.();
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
