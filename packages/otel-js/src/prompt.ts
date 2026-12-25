/** `prompt()`: a prompt managed in ctxflow for a block, with its spans marked (docs/sdk-spec.md, section 4.11). */
import { createHash, randomUUID } from "node:crypto";
import { context } from "@opentelemetry/api";
import { checked, outerConversation } from "./conversation.js";
import { PROMPT_CONTEXT_KEY, type PromptMark } from "./identity.js";
import { findPrompt, type Variant } from "./prompt-cache.js";

const NAME = /^[a-z0-9][a-z0-9._-]{0,127}$/;
const VARIABLE = /\{\{[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*\}\}/g;
const BUCKETS = 100;

export interface PromptOptions {
  /**
   * What the version is chosen by: the same key gets the same version. Default: the id of the
   * enclosing conversation, else a random value for this block. Same rules as a conversation id.
   */
  key?: string;
  /** The text of the block when there is no copy of the prompt. */
  fallback?: string;
}

/** The prompt of a block. */
export interface Prompt {
  readonly name: string;
  /** `null` when `text` is the fallback of the app. */
  readonly version: number | null;
  readonly text: string;
  /**
   * `text` with each `{{variable}}` replaced by its value, in one pass (a value is never
   * expanded). A missing variable is an `Error` and a value that is not text a `TypeError`, both
   * naming it; an extra value is ignored.
   */
  render(variables?: Readonly<Record<string, string>>): string;
}

function makePrompt(name: string, version: number | null, text: string): Prompt {
  const render = (variables: Readonly<Record<string, string>> = {}): string =>
    text.replace(VARIABLE, (_match, variable: string) => {
      if (!Object.hasOwn(variables, variable)) {
        throw new Error(`prompt "${name}" needs the variable "${variable}"`);
      }
      const value: unknown = variables[variable];
      if (typeof value !== "string") throw new TypeError(`${variable} must be text`);
      return value;
    });
  return { name, version, text, render };
}

/**
 * The variant of `key`: the same in every ctxflow SDK, to the bit. `variants` are in ascending
 * version and their weights sum 100. UTF-8 encodes a lone surrogate as U+FFFD.
 */
function assign(seed: string, key: string, variants: readonly Variant[]): Variant | undefined {
  const digest = createHash("sha256")
    .update(Buffer.from(`${seed}:${key}`, "utf8"))
    .digest();
  const bucket = digest.readUInt32BE(0) % BUCKETS;
  let total = 0;
  return variants.find((variant) => (total += variant.weight) > bucket);
}

/**
 * Run `fn` with the live version of the prompt `name`, and mark the spans started inside. The
 * version is chosen when the block starts, from `options.key`, else the id of the enclosing
 * conversation, else a random value, so one conversation keeps its version. The download is kept
 * for 60 seconds and then refreshed in the background; only the first use waits for it (2 seconds
 * at most). Without a copy the block takes `options.fallback`, or rejects with an `Error`.
 *
 * Every span that starts inside has `ctxflow.prompt.name` and `ctxflow.prompt.version` (only the
 * name with the fallback), also after an `await`. The marks follow the async context as those of
 * `conversation()` do: they are process-local, never in the baggage, and the inner block wins. No
 * span is opened and the span around the block is not marked.
 *
 * A bad argument rejects with a `TypeError` that names it, also with a fallback. An error of `fn`
 * rejects unchanged.
 */
export function prompt<T>(name: string, fn: (prompt: Prompt) => T | PromiseLike<T>): Promise<T>;
export function prompt<T>(
  name: string,
  options: PromptOptions | undefined,
  fn: (prompt: Prompt) => T | PromiseLike<T>,
): Promise<T>;
export async function prompt<T>(
  name: string,
  a: PromptOptions | undefined | ((prompt: Prompt) => T | PromiseLike<T>),
  b?: (prompt: Prompt) => T | PromiseLike<T>,
): Promise<T> {
  const options = typeof a === "function" ? {} : (a ?? {});
  const fn = typeof a === "function" ? a : b;
  if (typeof fn !== "function") throw new TypeError("prompt() needs a function to run");
  if (typeof name !== "string" || !NAME.test(name)) {
    throw new TypeError("name must match [a-z0-9][a-z0-9._-]{0,127}");
  }
  const { key, fallback } = options;
  if (key !== undefined) checked("key", key);
  if (fallback !== undefined && typeof fallback !== "string") {
    throw new TypeError("fallback must be text");
  }
  const base = context.active();
  const found = await findPrompt(name);
  let variant: Variant | undefined;
  if ("answer" in found) {
    const chosenBy = key ?? outerConversation(base).id ?? randomUUID();
    variant = assign(found.answer.seed, chosenBy, found.answer.variants);
  } else if (fallback === undefined) {
    throw new Error(`prompt "${name}" is not available and has no fallback: ${found.cause}`);
  }
  // Without a variant there is no copy, so there is a fallback: the weights of an answer sum 100.
  const chosen = makePrompt(name, variant?.version ?? null, variant?.text ?? fallback ?? "");
  const mark: PromptMark = { name, version: chosen.version };
  return context.with(base.setValue(PROMPT_CONTEXT_KEY, mark), () => fn(chosen));
}
