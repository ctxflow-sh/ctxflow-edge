/** `conversation()`: put the identity keys in the baggage for a block of code (docs/sdk-spec.md, section 4.3). */
import { context, propagation, type Context } from "@opentelemetry/api";
import { GEN_AI_CONVERSATION_ID, SESSION_ID, TURN, USER_ID } from "@ctxflow/semconv";
import { pyTrim } from "./config.js";
import { MAX_VALUE_LENGTH, TITLE_CONTEXT_KEY, codePointLength, parseTurn } from "./identity.js";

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

/** The context with the identity in its baggage (and the title, if any, in a local key). Throws `TypeError` naming the invalid argument. */
export function conversationContext(
  id: string,
  options: ConversationOptions = {},
  base: Context = context.active(),
): Context {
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

/**
 * Run `fn` with the conversation identity in the baggage; spans started inside (also after an
 * `await`) carry it. Nests: the inner call overrides the keys it sets and keeps the rest. The title
 * is kept by an inner call with the same id, dropped by one with another id, and replaced by an
 * inner `title`.
 */
export function conversation<T>(id: string, fn: () => T): T;
export function conversation<T>(id: string, options: ConversationOptions, fn: () => T): T;
export function conversation<T>(id: string, a: ConversationOptions | (() => T), b?: () => T): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("conversation() needs a function to run");
  return context.with(conversationContext(id, options), fn);
}
