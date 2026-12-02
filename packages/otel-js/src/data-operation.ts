/** What a tool or a call does to the client system (C7): `read`, `write`, `update` or `delete` (docs/sdk-spec.md, section 4.7). */
import { trace, type AnyValue } from "@opentelemetry/api";
import { DATA_OPERATION, DataOperation } from "@ctxflow/semconv";

const OPERATIONS: readonly unknown[] = Object.values(DataOperation);

/**
 * The C7 attribute of a declared operation (same output as the Python `data_operation`). `{}` if
 * `operation` is not `read`, `write`, `update` or `delete`; it never throws.
 */
export function dataOperation(operation: DataOperation): Record<string, AnyValue> {
  return OPERATIONS.includes(operation) ? { [DATA_OPERATION]: operation } : {};
}

/** Write `dataOperation(...)` on the active span (the tool or the call). No recording span, no effect. */
export function declareDataOperation(operation: DataOperation): void {
  const span = trace.getActiveSpan();
  if (span === undefined || !span.isRecording()) return;
  span.setAttributes(dataOperation(operation));
}
