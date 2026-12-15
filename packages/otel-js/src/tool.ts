/** `tool()`: mark one tool call by hand, as an `execute_tool <name>` span (docs/sdk-spec.md, section 4.9). */
import { SpanKind, trace } from "@opentelemetry/api";
import {
  CTXFLOW_TOOL_NAME,
  OPERATION_EXECUTE_TOOL,
  TOOL_CALL_ID,
  TOOL_KIND,
  ToolKind,
} from "@ctxflow/semconv";
import { checked } from "./conversation.js";
import { runInSpan, setErrorType } from "./span-block.js";
import { VERSION } from "./version.js";

export interface ToolOptions {
  /** The id the model gave to the call: `ctxflow.tool.call_id`. */
  callId?: string;
}

/**
 * Run `fn` as one tool call: an `execute_tool <name>` span that is current while it runs, with
 * `ctxflow.tool.kind` `tool`, `ctxflow.tool.name` and, with `options.callId`, `ctxflow.tool.call_id`.
 * The status stays unset when `fn` returns. An error (a throw or a rejection) is recorded on the
 * span (exception event, ERROR status, `error.type`: the class name of the error) and rethrown
 * unchanged. If `fn` returns a promise, the span ends when it settles. Use it when no
 * instrumentation makes a span for the tool calls of your agent. `name` and `callId` are non-empty,
 * trimmed, at most 256 characters (`TypeError` otherwise). Same span as Python `tool` and PHP
 * `tool()`.
 */
export function tool<T>(name: string, fn: () => T): T;
export function tool<T>(name: string, options: ToolOptions, fn: () => T): T;
export function tool<T>(name: string, a: ToolOptions | (() => T), b?: () => T): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("tool() needs a function to run");
  const attributes = {
    [TOOL_KIND]: ToolKind.TOOL,
    [CTXFLOW_TOOL_NAME]: checked("name", name),
    ...(options.callId === undefined ? {} : { [TOOL_CALL_ID]: checked("callId", options.callId) }),
  };
  const tracer = trace.getTracer("@ctxflow/otel", VERSION);
  return tracer.startActiveSpan(
    `${OPERATION_EXECUTE_TOOL} ${name}`,
    { kind: SpanKind.INTERNAL, attributes },
    (span) => runInSpan(span, () => fn(), undefined, setErrorType),
  );
}
