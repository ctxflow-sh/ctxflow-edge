/** Identity keys: baggage to span attributes (docs/sdk-spec.md, section 4). */
import {
  context,
  createContextKey,
  propagation,
  type Attributes,
  type Context,
} from "@opentelemetry/api";
import type { Span, SpanProcessor } from "@opentelemetry/sdk-trace";
import {
  BAGGAGE_KEYS,
  CONVERSATION_ID,
  CONVERSATION_TITLE,
  END_USER_ID,
  INGEST_PARSE_SPAN,
  PIPELINE_ID,
  PIPELINE_NAME,
  PIPELINE_PARENT_ID,
  PROMPT_NAME,
  PROMPT_VERSION,
  SOURCE_MODIFIED_AT,
} from "@ctxflow/semconv";
import { pyTrim } from "./config.js";
import {
  SOURCE_MODIFIED_AT_CONTEXT_KEY,
  sourceModifiedAtAttributes,
} from "./source-modified-at.js";

/** The baggage keys of the registry: the identity keys and the pipeline keys, all copied as text. */
export const STRING_KEYS: readonly string[] = BAGGAGE_KEYS;
export const MAX_VALUE_LENGTH = 256;
/**
 * Process-local context key of the conversation title. It is NOT baggage: baggage travels to other
 * services, and a title may name a person.
 */
export const TITLE_CONTEXT_KEY = createContextKey(CONVERSATION_TITLE);
/**
 * Process-local context key of the conversation marks of a `conversation()`
 * block (always set): a record of `ctxflow.conversation.id` / `ctxflow.end_user.id`. The `IdentityProcessor`
 * copies it to every span started inside; it is never in the baggage, so it does not cross a
 * service boundary.
 */
export const CONVERSATION_CONTEXT_KEY = createContextKey("ctxflow.conversation");
/**
 * Process-local context key of the enclosing `pipeline()` block: its id, name and parent. It is set
 * whether or not the pipeline goes to the baggage, so the parent of a nested pipeline and the id on
 * `dataWriteSpan` do not depend on the baggage.
 */
export const PIPELINE_CONTEXT_KEY = createContextKey("ctxflow.pipeline");

/**
 * Process-local context key of the enclosing `prompt()` block: a `PromptMark`. It is never in the
 * baggage.
 */
export const PROMPT_CONTEXT_KEY = createContextKey("ctxflow.prompt");

/** The prompt of a `prompt()` block; `version` is `null` with the fallback of the app. */
export interface PromptMark {
  readonly name: string;
  readonly version: number | null;
}

function isPromptMark(value: unknown): value is PromptMark {
  return typeof value === "object" && value !== null && "name" in value && "version" in value;
}

/** Name and version of the enclosing `prompt()` block in `base`; empty outside one. */
function promptAttributes(base: Context): Attributes {
  const mark: unknown = base.getValue(PROMPT_CONTEXT_KEY);
  if (!isPromptMark(mark)) return {};
  return {
    [PROMPT_NAME]: mark.name,
    ...(mark.version === null ? {} : { [PROMPT_VERSION]: mark.version }),
  };
}

/** Whether a `conversation()` / `pipeline()` block marked a span; see `touch`. */
export interface MarkUse {
  used: boolean;
}

/**
 * Process-local context keys of the `MarkUse` of the innermost block of each kind. The processor
 * sets `used` when it applies the block's local mark to a span that starts inside; the block sets
 * it when it marks the span that was active at entry.
 */
export const CONVERSATION_USE_KEY = createContextKey("ctxflow.conversation.use");
export const PIPELINE_USE_KEY = createContextKey("ctxflow.pipeline.use");

function isMarkUse(value: unknown): value is MarkUse {
  return typeof value === "object" && value !== null && "used" in value;
}

/**
 * The `MarkUse` for a block with id `blockId` in `base`: the one of the enclosing local block when
 * that block has the same id (a reopen), so a span marked inside either counts for both.
 */
export function blockUse(
  key: symbol,
  outerId: string | undefined,
  blockId: string,
  base: Context,
): MarkUse {
  const outer: unknown = base.getValue(key);
  return isMarkUse(outer) && outerId === blockId ? outer : { used: false };
}

function touch(key: symbol, ctx: Context): void {
  const use: unknown = ctx.getValue(key);
  if (isMarkUse(use)) use.used = true;
}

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

const PIPELINE_KEYS: ReadonlySet<string> = new Set([
  PIPELINE_ID,
  PIPELINE_NAME,
  PIPELINE_PARENT_ID,
]);

/** What a pipeline mark puts on a span: the id and, when there are, the name and the parent. */
export function pipelineAttributes(mark: PipelineMark): Attributes {
  return {
    [PIPELINE_ID]: mark.id,
    ...(mark.name === undefined ? {} : { [PIPELINE_NAME]: mark.name }),
    ...(mark.parent === undefined ? {} : { [PIPELINE_PARENT_ID]: mark.parent }),
  };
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

/** `value` trimmed, if it is a string that is not empty once trimmed (internal: not exported from the package). */
export function cleanTitle(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const text = pyTrim(value);
  return text !== "" ? text : undefined;
}

/**
 * What the local conversation mark of `base` puts on a span: the id, the end user and the title
 * (when valid); empty outside a `conversation()` block.
 */
export function conversationAttributes(base: Context): Attributes {
  const local: unknown = base.getValue(CONVERSATION_CONTEXT_KEY);
  if (typeof local !== "object" || local === null || !(CONVERSATION_ID in local)) return {};
  const marks: Attributes = {};
  for (const [key, value] of Object.entries(local)) {
    if (typeof value === "string") marks[key] = value;
  }
  const title = cleanTitle(base.getValue(TITLE_CONTEXT_KEY));
  if (title !== undefined) marks[CONVERSATION_TITLE] = title;
  return marks;
}

/**
 * On span start, copies the identity keys from the baggage to the span, then the process-local marks
 * of the enclosing `conversation()`, `pipeline()` and `prompt()` blocks (each replaces the keys of its kind as a whole),
 * and, on an `ingest.parse` span, the time of the enclosing `sourceModifiedAt()` block. Never throws.
 */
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

  /** The attributes with the process-local marks over the baggage values; a local pipeline mark replaces the whole pipeline mark. */
  private withLocalMarks(attributes: Attributes, parentContext: Context): Attributes {
    const local: unknown = parentContext.getValue(CONVERSATION_CONTEXT_KEY);
    let marks: Attributes = { ...attributes };
    if (typeof local === "object" && local !== null && CONVERSATION_ID in local) {
      // The local mark replaces both keys: a missing end user is not taken from the baggage.
      marks = Object.fromEntries(
        Object.entries(marks).filter(([key]) => key !== CONVERSATION_ID && key !== END_USER_ID),
      );
      for (const [key, value] of Object.entries(local)) {
        if (typeof value === "string") marks[key] = value;
      }
      touch(CONVERSATION_USE_KEY, parentContext);
    }
    const pipeline = currentPipeline(parentContext);
    if (pipeline === undefined) return marks;
    touch(PIPELINE_USE_KEY, parentContext);
    const kept = Object.entries(marks).filter(([key]) => !PIPELINE_KEYS.has(key));
    return { ...Object.fromEntries(kept), ...pipelineAttributes(pipeline) };
  }

  onStart(span: Span, parentContext: Context): void {
    const baggage = propagation.getBaggage(parentContext);
    const attributes: Attributes = {};
    for (const key of STRING_KEYS) {
      const value = baggage?.getEntry(key)?.value;
      if (value !== undefined) attributes[key] = value;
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
    const marks = this.withLocalMarks(attributes, parentContext);
    // The two prompt keys go together: a name the span already has keeps its own version.
    if (!(PROMPT_NAME in span.attributes)) Object.assign(marks, promptAttributes(parentContext));
    for (const [key, value] of Object.entries(marks)) {
      if (!(key in span.attributes) && value !== undefined) missing[key] = value;
    }
    span.setAttributes(missing);
    if (span.name === INGEST_PARSE_SPAN && !(SOURCE_MODIFIED_AT in span.attributes)) {
      const modifiedAt: unknown = parentContext.getValue(SOURCE_MODIFIED_AT_CONTEXT_KEY);
      span.setAttributes(sourceModifiedAtAttributes(modifiedAt));
    }
  }

  onEnd(): void {}

  forceFlush(): Promise<void> {
    return Promise.resolve();
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }
}
