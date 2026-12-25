/** `conversation()`: marks the spans of a block with the conversation; it opens no span (docs/sdk-spec.md, section 4.3). */
import { context, propagation, type Context } from "@opentelemetry/api";
import { runMarked } from "./span-block.js";
import { agentTurn, type AgentTurn } from "./agent-turn.js";
import { markActiveSpan, warnUnmarked } from "./active-span.js";
import { CONVERSATION_ID, END_USER_ID } from "@ctxflow/semconv";
import { pyTrim } from "./config.js";
import {
  CONVERSATION_CONTEXT_KEY,
  CONVERSATION_USE_KEY,
  MAX_VALUE_LENGTH,
  conversationAttributes,
  blockUse,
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

/** The options of a conversation that opens a turn. */
export type ConversationTurnOptions = ConversationOptions & {
  /**
   * The agent of the turn: the block also opens the span `invoke_agent <turn>` (as `agentTurn(turn, ...)`
   * does inside the block) and receives it. The turn span is the mark, so the block never warns. Same
   * validation as the id: a non-empty string, trimmed, at most 256 characters.
   */
  turn: string;
};

/** Whether `fn`, given no `turn`, is the block with no parameter (the overloads allow no other). */
function takesNoTurn<T>(
  fn: (() => T) | ((turn: AgentTurn) => T),
  turn: string | undefined,
): fn is () => T {
  return turn === undefined && typeof fn === "function";
}

function hasTurn(options: ConversationOptions): options is ConversationTurnOptions {
  return "turn" in options && options.turn !== undefined;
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

/** The `(id, end user)` of the conversation around `base`: the local mark, else the baggage. */
export function outerConversation(base: Context): { id?: string; endUser?: string } {
  const local: unknown = base.getValue(CONVERSATION_CONTEXT_KEY);
  if (typeof local === "object" && local !== null && CONVERSATION_ID in local) {
    const { [CONVERSATION_ID]: id, [END_USER_ID]: endUser } = local as Record<string, unknown>;
    if (typeof id === "string") return { id, ...(typeof endUser === "string" ? { endUser } : {}) };
  }
  const baggage = propagation.getBaggage(base);
  const id = baggage?.getEntry(CONVERSATION_ID)?.value;
  const endUser = baggage?.getEntry(END_USER_ID)?.value;
  return { ...(id === undefined ? {} : { id }), ...(endUser === undefined ? {} : { endUser }) };
}

/**
 * The context for the block. The conversation keys of the baggage around it never leak inside. A
 * block with the id of the enclosing conversation reopens it and keeps its title and end user
 * unless it passes its own; another id inherits nothing. The marks and the title are in the local
 * context; with `propagate` the id and the end user are also in the baggage.
 */
function markedContext(
  entries: Record<string, string>,
  title: string | undefined,
  base: Context,
  propagate: boolean,
): Context {
  const outer = outerConversation(base);
  const same = outer.id === entries[CONVERSATION_ID];
  const marks = { ...entries };
  if (marks[END_USER_ID] === undefined && same && outer.endUser !== undefined) {
    marks[END_USER_ID] = outer.endUser;
  }
  const outerTitle: unknown = base.getValue(TITLE_CONTEXT_KEY);
  const kept = title ?? (same && typeof outerTitle === "string" ? outerTitle : undefined);
  let baggage = propagation.getBaggage(base) ?? propagation.createBaggage();
  baggage = baggage.removeEntry(CONVERSATION_ID).removeEntry(END_USER_ID);
  if (propagate) {
    for (const [key, value] of Object.entries(marks)) baggage = baggage.setEntry(key, { value });
  }
  return propagation
    .setBaggage(base, baggage)
    .setValue(CONVERSATION_CONTEXT_KEY, marks)
    .setValue(TITLE_CONTEXT_KEY, kept);
}

/** The context with the marks (in its baggage only with `propagate: true`; the title, if any, in a local key). Throws `TypeError` naming the invalid argument. */
export function conversationContext(
  id: string,
  options: ConversationOptions = {},
  base: Context = context.active(),
): Context {
  const { entries, title } = conversationMark(id, options);
  return markedContext(entries, title, base, options.propagate === true);
}

/**
 * Run `fn` with the spans started inside marked with the conversation: `ctxflow.conversation.id` and,
 * when passed, `ctxflow.end_user.id` and `ctxflow.conversation.title`. The span active at the call
 * gets the same marks, unless it already belongs to another conversation (first mark wins: an
 * enclosing block or an earlier call with another id). A block that marks no span at all logs one
 * `diag.warn` per process. It opens no span: a turn
 * (`agentTurn`) or a step started inside carries the marks, and with no active span it starts a
 * trace, so two turns are two traces with the same conversation id. An error (a throw or a
 * rejection) is rethrown unchanged, and recorded on the span that was active at the call, if any
 * (exception event with `ctxflow.conversation.id`, ERROR status). With `options.turn` it also
 * opens that agent's turn (`invoke_agent <turn>`) inside the marks and passes it to `fn`; an error
 * is recorded on the turn span as in `agentTurn`. A promise returned by `fn` comes back as a derived promise (the
 * result of its `then`), not the same object; it settles like `fn`'s, and the marks reach the
 * spans started after an `await`.
 *
 * By default the marks are in the process-local context only (this process's spans carry them, the
 * baggage does not). With `propagate: true` the id and the end user are also in the baggage and
 * travel to other services, in plain headers, to every service called (third parties too). The
 * conversation keys of an outer block never leak into the baggage inside. A call with the id of
 * the enclosing conversation (this process's mark or the baggage) reopens it: it keeps the outer
 * title and end user unless it passes its own. Another id inherits nothing. The title never goes
 * in the baggage.
 */
export function conversation<T>(
  id: string,
  options: ConversationTurnOptions,
  fn: (turn: AgentTurn) => T,
): T;
export function conversation<T>(id: string, fn: () => T): T;
export function conversation<T>(id: string, options: ConversationOptions, fn: () => T): T;
export function conversation<T>(
  id: string,
  a: ConversationOptions | ConversationTurnOptions | (() => T),
  b?: (turn: AgentTurn) => T,
): T {
  const options = typeof a === "function" ? {} : a;
  const fn = typeof a === "function" ? a : b;
  if (fn === undefined) throw new TypeError("conversation() needs a function to run");
  const { entries, title } = conversationMark(id, options);
  const turn = hasTurn(options) ? checked("turn", options.turn) : undefined;
  const base = context.active();
  const localMark: unknown = base.getValue(CONVERSATION_CONTEXT_KEY);
  const localId =
    typeof localMark === "object" && localMark !== null && CONVERSATION_ID in localMark
      ? localMark[CONVERSATION_ID]
      : undefined;
  const use = blockUse(
    CONVERSATION_USE_KEY,
    typeof localId === "string" ? localId : undefined,
    id,
    base,
  );
  const ctx = markedContext(entries, title, base, options.propagate === true).setValue(
    CONVERSATION_USE_KEY,
    use,
  );
  if (
    markActiveSpan(CONVERSATION_ID, id, conversationAttributes(ctx), outerConversation(base).id)
  ) {
    use.used = true;
  }
  const run = (): T => {
    if (turn !== undefined) return agentTurn(turn, fn);
    // Without `turn` the overloads say `fn` takes no argument; the guard tells the type checker.
    if (takesNoTurn(fn, turn)) return fn();
    throw new TypeError("conversation(): a block that takes a turn needs options.turn");
  };
  return runMarked(ctx, run, { [CONVERSATION_ID]: entries[CONVERSATION_ID] }, () => {
    if (!use.used) warnUnmarked("conversation");
  });
}
