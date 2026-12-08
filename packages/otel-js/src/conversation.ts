/** `conversation()`: a `conversation` span that marks the conversation, with the identity in the baggage by default (docs/sdk-spec.md, section 4.3). */
import {
  context,
  propagation,
  SpanKind,
  trace,
  type Attributes,
  type Context,
} from "@opentelemetry/api";
import {
  CONVERSATION_SPAN,
  CONVERSATION_TITLE,
  GEN_AI_CONVERSATION_ID,
  SESSION_ID,
  TURN,
  USER_ID,
} from "@ctxflow/semconv";
import { pyTrim } from "./config.js";
import { MAX_VALUE_LENGTH, TITLE_CONTEXT_KEY, codePointLength, parseTurn } from "./identity.js";
import { runInSpan } from "./span-block.js";
import { VERSION } from "./version.js";

export interface ConversationOptions {
  userId?: string;
  sessionId?: string;
  /** Index of the turn: a safe integer, a `bigint` or a string of ASCII digits, in [0, 2**63-1]. */
  turn?: number | bigint | string;
  /**
   * Readable title of the conversation, set as `ctxflow.conversation.title` on the spans started
   * inside. Free text: it is trimmed, and only an empty one (after trimming) or one longer than
   * 256 characters throws. Never put in the baggage: it stays in the process.
   */
  title?: string;
  /**
   * Put the identity keys in the baggage (default `true`): the `IdentityProcessor` then copies them
   * to every span started inside and the baggage propagator sends them to other services. With
   * `false` the mark is on the `conversation` span alone and nothing travels.
   */
  propagate?: boolean;
}

export function checked(name: string, value: string): string {
  if (
    typeof value !== "string" ||
    value === "" ||
    value !== pyTrim(value) ||
    codePointLength(value) > MAX_VALUE_LENGTH
  ) {
    throw new TypeError(
      `${name} must be a non-empty string without surrounding whitespace, at most ${String(MAX_VALUE_LENGTH)} characters`,
    );
  }
  return value;
}

/** The title trimmed: free text, so surrounding white space is not an error; empty or over the limit is. */
export function checkedTitle(value: string): string {
  const title = typeof value === "string" ? pyTrim(value) : "";
  if (title === "" || codePointLength(title) > MAX_VALUE_LENGTH) {
    throw new TypeError(
      `title must be a non-empty string, at most ${String(MAX_VALUE_LENGTH)} characters after trimming`,
    );
  }
  return title;
}

/** The validated mark of a conversation: the baggage entries, the span attributes and the title. */
function conversationMark(
  id: string,
  options: ConversationOptions,
): { entries: Record<string, string>; title: string | undefined } {
  const entries: Record<string, string> = {
    [GEN_AI_CONVERSATION_ID]: checked("conversation_id", id),
  };
  if (options.userId !== undefined) entries[USER_ID] = checked("user_id", options.userId);
  if (options.sessionId !== undefined)
    entries[SESSION_ID] = checked("session_id", options.sessionId);
  if (options.turn !== undefined) {
    const turn = parseTurn(options.turn);
    if (turn === undefined) throw new TypeError("turn must be an integer in [0, 2**63-1]");
    entries[TURN] = typeof options.turn === "string" ? options.turn : String(turn);
  }
  const title = options.title === undefined ? undefined : checkedTitle(options.title);
  return { entries, title };
}

/** The context for the block: the baggage and the title as they are to be inherited. */
function inheritedContext(
  id: string,
  entries: Record<string, string>,
  title: string | undefined,
  base: Context,
): Context {
  let baggage = propagation.getBaggage(base) ?? propagation.createBaggage();
  for (const [key, value] of Object.entries(entries)) baggage = baggage.setEntry(key, { value });
  const previousId = (propagation.getBaggage(base) ?? propagation.createBaggage()).getEntry(
    GEN_AI_CONVERSATION_ID,
  )?.value;
  let ctx = propagation.setBaggage(base, baggage);
  if (title !== undefined) {
    ctx = ctx.setValue(TITLE_CONTEXT_KEY, title);
  } else if (previousId !== id) {
    // A different conversation does not inherit the title of the outer one.
    ctx = ctx.setValue(TITLE_CONTEXT_KEY, undefined);
  }
  return ctx;
}

/** The context with the identity in its baggage (and the title, if any, in a local key). Throws `TypeError` naming the invalid argument. */
export function conversationContext(
  id: string,
  options: ConversationOptions = {},
  base: Context = context.active(),
): Context {
  const { entries, title } = conversationMark(id, options);
  return inheritedContext(id, entries, title, base);
}

/**
 * Run `fn` inside a `conversation` span (kind INTERNAL, current inside) that carries
 * `gen_ai.conversation.id` and, when passed, `user.id`, `session.id` and
 * `ctxflow.conversation.title`. An error marks the span and is rethrown; if `fn` returns a
 * promise, the span ends when it settles.
 *
 * With `propagate` (the default) the identity is also in the baggage: spans started inside (also
 * after an `await`) carry it and it travels to other services. Nests: the inner call overrides the
 * keys it sets and keeps the rest. The title is kept by an inner call with the same id, dropped by
 * one with another id, and replaced by an inner `title`; it never goes in the baggage. With
 * `propagate: false` the mark is on the `conversation` span alone.
 */
export function conversation<T>(id: string, fn: () => T): T;
export function conversation<T>(id: string, options: ConversationOptions, fn: () => T): T;
export function conversation<T>(id: string, a: ConversationOptions | (() => T), b?: () => T): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("conversation() needs a function to run");
  const { entries, title } = conversationMark(id, options);
  const base = context.active();
  const ctx = options.propagate === false ? base : inheritedContext(id, entries, title, base);
  const attributes: Attributes = {};
  for (const [key, value] of Object.entries(entries)) if (key !== TURN) attributes[key] = value;
  if (title !== undefined) attributes[CONVERSATION_TITLE] = title;
  const span = trace
    .getTracer("@ctxflow/otel", VERSION)
    .startSpan(CONVERSATION_SPAN, { kind: SpanKind.INTERNAL, attributes }, ctx);
  return context.with(trace.setSpan(ctx, span), () => runInSpan(span, fn));
}
