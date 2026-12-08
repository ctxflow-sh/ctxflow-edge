/** Identity keys: baggage to span attributes (docs/sdk-spec.md, section 4). */
import {
  context,
  createContextKey,
  propagation,
  type Attributes,
  type Context,
} from "@opentelemetry/api";
import type { Span, SpanProcessor } from "@opentelemetry/sdk-trace";
import { BAGGAGE_KEYS, CONVERSATION_TITLE, TURN } from "@ctxflow/semconv";
import { pyTrim } from "./config.js";

/** The baggage keys of the registry copied as text: the identity keys and the pipeline keys (`ctxflow.turn` is an integer). */
export const STRING_KEYS: readonly string[] = BAGGAGE_KEYS.filter((key) => key !== TURN);
export const MAX_VALUE_LENGTH = 256;
/** Largest turn the SDK can put in a span attribute: an OpenTelemetry JS number is exact up to 2^53 - 1. */
export const MAX_ATTRIBUTE_TURN = BigInt(Number.MAX_SAFE_INTEGER);
/**
 * Process-local context key of the conversation title. It is NOT baggage: baggage travels to other
 * services, and a title may name a person.
 */
export const TITLE_CONTEXT_KEY = createContextKey(CONVERSATION_TITLE);
/**
 * Process-local context key of the enclosing `pipeline()` block: its id, name and parent. It is set
 * whether or not the pipeline goes to the baggage, so the parent of a nested pipeline and the id on
 * `dataWriteSpan` do not depend on the baggage.
 */
export const PIPELINE_CONTEXT_KEY = createContextKey("ctxflow.pipeline");
const INT64_MAX = 2n ** 63n - 1n;
const DIGITS = /^[0-9]+$/;

/** The pipeline of a `pipeline()` block of this process, as the context key keeps it. */
export interface PipelineMark {
  readonly id: string;
  readonly name?: string | undefined;
  readonly parent?: string | undefined;
}

function isPipelineMark(value: unknown): value is PipelineMark {
  return (
    typeof value === "object" && value !== null && "id" in value && typeof value.id === "string"
  );
}

/** The `PipelineMark` of the enclosing `pipeline()` block in `base`, or `undefined` outside one. */
export function currentPipeline(base: Context = context.active()): PipelineMark | undefined {
  const value: unknown = base.getValue(PIPELINE_CONTEXT_KEY);
  return isPipelineMark(value) ? value : undefined;
}

/** Length in Unicode code points, as the spec counts it (`.length` counts UTF-16 units). */
export function codePointLength(text: string): number {
  if (text.length <= MAX_VALUE_LENGTH) return text.length; // never more code points than units
  return Array.from(text).length;
}

/** `value` as an int64 turn (>= 0), or `undefined`. Accepts ASCII digit strings and integers (not booleans). */
export function parseTurn(value: unknown): bigint | undefined {
  let turn: bigint;
  if (typeof value === "string" && value.length <= MAX_VALUE_LENGTH && DIGITS.test(value)) {
    turn = BigInt(value);
  } else if (typeof value === "bigint") {
    turn = value;
  } else if (typeof value === "number" && Number.isSafeInteger(value)) {
    turn = BigInt(value);
  } else {
    return undefined;
  }
  return turn >= 0n && turn <= INT64_MAX ? turn : undefined;
}

/** `value` trimmed, if it is a string of 1 to 256 code points once trimmed, else `undefined`. */
/** `value` trimmed, if it is a string of 1 to 256 characters once trimmed (internal: not exported from the package). */
export function cleanTitle(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const text = pyTrim(value);
  return text !== "" && codePointLength(text) <= MAX_VALUE_LENGTH ? text : undefined;
}

/** On span start, copies the identity keys from the baggage to the span. Never throws. */
export class IdentityProcessor implements SpanProcessor {
  private readonly warned = new Set<string>();

  /** `warn` receives one message per key and processor (default: `console.warn`). */
  constructor(private readonly warn: (message: string) => void = console.warn) {}

  private reject(key: string, value: string, reason: string, source = "baggage"): void {
    if (this.warned.has(key)) return;
    this.warned.add(key);
    this.warn(
      `ctxflow: ignoring ${source} ${key}=${JSON.stringify(Array.from(value).slice(0, 64).join(""))}: ${reason}`,
    );
  }

  onStart(span: Span, parentContext: Context): void {
    const baggage = propagation.getBaggage(parentContext);
    const attributes: Attributes = {};
    for (const key of STRING_KEYS) {
      const value = baggage?.getEntry(key)?.value;
      if (value === undefined) continue;
      if (codePointLength(value) > MAX_VALUE_LENGTH) {
        this.reject(key, value, `longer than ${String(MAX_VALUE_LENGTH)} characters`);
      } else {
        attributes[key] = value;
      }
    }
    const raw = baggage?.getEntry(TURN)?.value;
    if (raw !== undefined) {
      const turn = parseTurn(raw);
      if (turn === undefined) {
        this.reject(TURN, raw, "not an integer in [0, 2**63-1]");
      } else if (turn > MAX_ATTRIBUTE_TURN) {
        this.reject(TURN, raw, "above 2**53-1, which an OpenTelemetry JS attribute cannot hold");
      } else {
        attributes[TURN] = Number(turn);
      }
    }
    const rawTitle: unknown = parentContext.getValue(TITLE_CONTEXT_KEY);
    if (rawTitle !== undefined) {
      const title = cleanTitle(rawTitle);
      if (title !== undefined) {
        attributes[CONVERSATION_TITLE] = title;
      } else {
        const size = typeof rawTitle === "string" ? codePointLength(rawTitle) : typeof rawTitle;
        this.reject(
          CONVERSATION_TITLE,
          `<${String(size)} characters>`,
          "not valid text",
          "context",
        );
      }
    }
    span.setAttributes(attributes);
  }

  onEnd(): void {}

  forceFlush(): Promise<void> {
    return Promise.resolve();
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }
}
