/** `conversation()`: marks the spans of a block with the conversation; it opens no span (docs/sdk-spec.md, section 4.3). */
import { context, propagation, type Context } from "@opentelemetry/api";
import { runMarked } from "./span-block.js";
import { CONVERSATION_ID, END_USER_ID } from "@ctxflow/semconv";
import { pyTrim } from "./config.js";
import {
  CONVERSATION_CONTEXT_KEY,
  MAX_VALUE_LENGTH,
  TITLE_CONTEXT_KEY,
  codePointLength,
} from "./identity.js";

export interface ConversationOptions {
  /** The end user of the conversation: `ctxflow.end_user.id`. */
  endUserId?: string;
  /**
   * Readable title of the conversation, set as `ctxflow.conversation.title` on the spans started
   * inside. Free text: it is trimmed, and only an empty one (after trimming) or one longer than
   * 256 characters throws. Never put in the baggage, with or without `propagate`: it stays in the
   * process, because free text may name a person.
   */
  title?: string;
  /**
   * Put the id and the end user in the baggage (default `false`). By default the marks are in the
   * process-local context only: the `IdentityProcessor` puts them on the spans of this process, and
   * they go to the backend with the spans. With `true` the baggage propagator also sends them to
   * other services in plain headers: every downstream service sees them, third parties too.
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

/** The validated mark of a conversation: the id and end user entries, and the title. */
function conversationMark(
  id: string,
  options: ConversationOptions,
): { entries: Record<string, string>; title: string | undefined } {
  const entries: Record<string, string> = {
    [CONVERSATION_ID]: checked("conversation_id", id),
  };
  if (options.endUserId !== undefined)
    entries[END_USER_ID] = checked("end_user_id", options.endUserId);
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
    CONVERSATION_ID,
  )?.value;
  // The baggage carries the marks now: a local mark of an outer block must not hide them.
  let ctx = propagation.setBaggage(base, baggage).setValue(CONVERSATION_CONTEXT_KEY, undefined);
  if (title !== undefined) {
    ctx = ctx.setValue(TITLE_CONTEXT_KEY, title);
  } else if (previousId !== id) {
    // A different conversation does not inherit the title of the outer one.
    ctx = ctx.setValue(TITLE_CONTEXT_KEY, undefined);
  }
  return ctx;
}

/**
 * `base` for a local block: the conversation keys leave the baggage (the block does not
 * inherit an outer conversation) and the marks and the title are in the local context only.
 */
function localContext(
  entries: Record<string, string>,
  title: string | undefined,
  base: Context,
): Context {
  let baggage = propagation.getBaggage(base) ?? propagation.createBaggage();
  baggage = baggage.removeEntry(CONVERSATION_ID).removeEntry(END_USER_ID);
  return propagation
    .setBaggage(base, baggage)
    .setValue(CONVERSATION_CONTEXT_KEY, { ...entries })
    .setValue(TITLE_CONTEXT_KEY, title);
}

/** The context with the marks (in its baggage only with `propagate: true`; the title, if any, in a local key). Throws `TypeError` naming the invalid argument. */
export function conversationContext(
  id: string,
  options: ConversationOptions = {},
  base: Context = context.active(),
): Context {
  const { entries, title } = conversationMark(id, options);
  return options.propagate === true
    ? inheritedContext(id, entries, title, base)
    : localContext(entries, title, base);
}

/**
 * Run `fn` with the spans started inside marked with the conversation: `ctxflow.conversation.id` and,
 * when passed, `ctxflow.end_user.id` and `ctxflow.conversation.title`. It opens no span: a turn
 * (`agentTurn`) or a step started inside carries the marks, and with no active span it starts a
 * trace, so two turns are two traces with the same conversation id. An error propagates unchanged;
 * a promise returned by `fn` is returned as it is, and the marks reach the spans started after an
 * `await`.
 *
 * With `propagate: true` the identity is also in the baggage and travels to other services, in
 * plain headers, to every service called (third parties too). The default is local.
 * Nests: the inner call overrides the keys it sets and keeps the rest. The title is kept by an
 * inner call with the same id, dropped by one with another id, and replaced by an inner `title`; it
 * never goes in the baggage. By default the marks are in the process-local context
 * only (this process's spans carry them, the baggage does not) and the block does not inherit the
 * conversation of an outer one.
 */
export function conversation<T>(id: string, fn: () => T): T;
export function conversation<T>(id: string, options: ConversationOptions, fn: () => T): T;
export function conversation<T>(id: string, a: ConversationOptions | (() => T), b?: () => T): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("conversation() needs a function to run");
  const { entries, title } = conversationMark(id, options);
  const base = context.active();
  const ctx =
    options.propagate === true
      ? inheritedContext(id, entries, title, base)
      : localContext(entries, title, base);
  return runMarked(ctx, fn);
}
