/** `agentTurn()`: mark one agent turn by hand, as an `invoke_agent <agent>` span (GenAI semconv). */
import { SpanKind, trace, type Span } from "@opentelemetry/api";
import { GEN_AI_OPERATION, OPERATION_INVOKE_AGENT } from "@ctxflow/semconv";
import { runInSpan } from "./span-block.js";
import { VERSION } from "./version.js";

/** OpenInference content keys: the question and the answer of the turn (plain text). */
const INPUT_VALUE = "input.value";
const OUTPUT_VALUE = "output.value";

/** The turn, as `agentTurn()` hands it to the block. */
export interface AgentTurn {
  /** Set `input.value` on the turn span: the question of the turn, as plain text. */
  setInput(text: string): void;
  /** Set `output.value` on the turn span: the answer of the turn, as plain text. */
  setOutput(text: string): void;
}

function setText(span: Span, key: string, text: string): void {
  if (typeof text !== "string") throw new TypeError(`${key} must be a string`);
  span.setAttribute(key, text);
}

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
 *
 * `block` receives the turn: `turn.setInput(question)` and `turn.setOutput(answer)` set `input.value`
 * and `output.value` on the span, as plain text (content keys like any other; the SDK does not drop
 * or mask them). They throw `TypeError` if the value is not a string. A block without parameter works.
 */
export function agentTurn<T>(agent: string, block: (turn: AgentTurn) => T): T {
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
    (span) =>
      runInSpan(
        span,
        () =>
          block({
            setInput: (text) => {
              setText(span, INPUT_VALUE, text);
            },
            setOutput: (text) => {
              setText(span, OUTPUT_VALUE, text);
            },
          }),
        undefined,
        setErrorType,
      ),
  );
}
