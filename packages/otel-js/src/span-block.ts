/** Run a block inside a span that ends when the block is done, also when it returns a promise. */
import { SpanStatusCode, type Span } from "@opentelemetry/api";

function markError(span: Span, error: unknown): void {
  span.recordException(error instanceof Error ? error : String(error));
  span.setStatus({
    code: SpanStatusCode.ERROR,
    message: error instanceof Error ? error.message : String(error),
  });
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
