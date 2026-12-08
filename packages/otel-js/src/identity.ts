/** Identity keys: baggage to span attributes (docs/sdk-spec.md, section 4). */
import {
  context,
  createContextKey,
  propagation,
  type Attributes,
  type Context,
} from "@opentelemetry/api";
import type { Span, SpanProcessor } from "@opentelemetry/sdk-trace";
import { BAGGAGE_KEYS, CONVERSATION_TITLE } from "@ctxflow/semconv";
import { pyTrim } from "./config.js";

/** The baggage keys of the registry: the identity keys and the pipeline keys, all copied as text. */
export const STRING_KEYS: readonly string[] = BAGGAGE_KEYS;
export const MAX_VALUE_LENGTH = 256;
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
    // A key the span has at start (the mark of a wrapper) is never overwritten by the baggage.
    const missing: Attributes = {};
    for (const [key, value] of Object.entries(attributes)) {
      if (!(key in span.attributes)) missing[key] = value;
    }
    span.setAttributes(missing);
  }

  onEnd(): void {}

  forceFlush(): Promise<void> {
    return Promise.resolve();
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }
}
