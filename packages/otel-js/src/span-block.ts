/** Run a block inside a span that ends when the block is done, also when it returns a promise. */
import { SpanStatusCode, type Span } from "@opentelemetry/api";

function isThenable(value: unknown): value is PromiseLike<unknown> {
  return (
    (typeof value === "object" || typeof value === "function") &&
    value !== null &&
    "then" in value &&
    typeof value.then === "function"
  );
}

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
 * `beforeEnd` runs first, once the block is done, and the span ends even if it throws.
 */
export function runInSpan<T>(
  span: Span,
  block: (span: Span) => Promise<T>,
  beforeEnd?: () => void,
): Promise<T>;
export function runInSpan<T>(span: Span, block: (span: Span) => T, beforeEnd?: () => void): T;
export function runInSpan(
  span: Span,
  block: (span: Span) => unknown,
  beforeEnd?: () => void,
): unknown {
  const finish = (failure?: { error: unknown }): void => {
    try {
      beforeEnd?.();
    } finally {
      if (failure !== undefined) markError(span, failure.error);
      span.end();
    }
  };
  let result: unknown;
  try {
    result = block(span);
  } catch (error) {
    finish({ error });
    throw error;
  }
  if (!isThenable(result)) {
    finish();
    return result;
  }
  return result.then(
    (value) => {
      finish();
      return value;
    },
    (error: unknown) => {
      finish({ error });
      throw error;
    },
  );
}
