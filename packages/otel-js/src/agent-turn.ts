/** `agentTurn()`: mark one agent turn by hand, as an `invoke_agent <agent>` span (GenAI semconv). */
import { SpanKind, trace, type Span } from "@opentelemetry/api";
import { GEN_AI_OPERATION, OPERATION_INVOKE_AGENT } from "@ctxflow/semconv";
import { runInSpan } from "./span-block.js";
import { VERSION } from "./version.js";

/** The class name of a thrown Error; `_OTHER` for anything else (OpenTelemetry `error.type`). */
function errorType(error: unknown): string {
  return error instanceof Error && error.constructor.name !== ""
    ? error.constructor.name
    : "_OTHER";
}

function setErrorType(span: Span, error: unknown): void {
  span.setAttribute("error.type", errorType(error));
}

/**
 * Run `block` as one agent turn: an `invoke_agent <agent>` span that is current while it runs, so
 * the LLM calls inside nest under it. The core makes the turn of the conversation from this span.
 * An error is recorded on the span (exception event, ERROR status, `error.type`: the class name of the error) and rethrown unchanged. If `block`
 * returns a promise, the span ends when it settles. Same span as the PHP `agentTurn()`.
 */
export function agentTurn<T>(agent: string, block: () => T): T {
  if (typeof agent !== "string" || agent === "") {
    throw new TypeError("agent must be a non-empty string");
  }
  const tracer = trace.getTracer("@ctxflow/otel", VERSION);
  return tracer.startActiveSpan(
    `invoke_agent ${agent}`,
    {
      kind: SpanKind.INTERNAL,
      attributes: { [GEN_AI_OPERATION]: OPERATION_INVOKE_AGENT, "gen_ai.agent.name": agent },
    },
    (span) => runInSpan(span, block, undefined, setErrorType),
  );
}
