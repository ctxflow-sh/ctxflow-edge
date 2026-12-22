/** `selection()` and `selectionSpan()`: a step that receives items and passes on some of them, as a `retrieval.select` span. */
import { SpanKind, trace, type Attributes, type Span } from "@opentelemetry/api";
import {
  CHUNKER_VERSION,
  DATA_SOURCE,
  EMBED_MODEL,
  RETRIEVAL_ITEM_HASHES,
  RETRIEVAL_ITEM_IDS,
  RETRIEVAL_ITEM_METADATA,
  RETRIEVAL_ITEM_SCORES,
  RETRIEVAL_ITEM_VERIFIABLE,
  RETRIEVAL_SELECT_SPAN,
  SELECTION_INPUT_HASHES,
  SELECTION_INPUT_IDS,
  SELECTION_INPUT_METADATA,
  SELECTION_INPUT_SCORES,
  SELECTION_NAME,
  SELECTION_REASON,
  SOURCE_HASH,
  SOURCE_ID,
  SOURCE_VERSION,
  TOOL_KIND,
  ToolKind,
} from "@ctxflow/semconv";
import { warnOnce } from "./active-span.js";
import { checked } from "./conversation.js";
import type { IdLike } from "./data-read.js";
import { asId, textHash } from "./hash.js";
import { MAX_VALUE_LENGTH, codePointLength } from "./identity.js";
import { runInSpan, setErrorType } from "./span-block.js";
import { VERSION } from "./version.js";

export interface SelectionOptions<T = unknown> {
  /** Short label of why the step leaves items out, for example `token budget`: `ctxflow.selection.reason`. */
  reason?: string;
  /** The data source the items are records of: `ctxflow.data.source`. */
  source?: string;
  /** The id of an item, when it is not in `nodeId`, `node_id`, `id_` or `id`. */
  key?: (item: T) => IdLike | null | undefined;
}

export interface SelectionSpanOptions<T> extends SelectionOptions<T> {
  /** What the step receives. */
  items: readonly T[];
}

/** The running step, as `selectionSpan()` hands it to the block. */
export interface SelectionStep<T> {
  readonly span: Span;
  /** Declare items the step passes on, as items or as ids. Calls add up; `keep([])` says nothing was kept. */
  keep(kept: readonly (T | IdLike)[]): void;
}

/** The element type of the first parameter of `F`. */
type ItemOf<F> = F extends (items: infer I, ...rest: never[]) => unknown
  ? I extends readonly (infer T)[]
    ? T
    : unknown
  : unknown;

const ID_FIELDS = ["node_id", "nodeId", "id_", "id"] as const;
const TEXT_FIELDS = ["text", "content", "pageContent", "page_content"] as const;
/** The source keys: the only metadata of an item that leaves. */
const SOURCE_KEYS = [SOURCE_ID, SOURCE_VERSION, SOURCE_HASH, CHUNKER_VERSION, EMBED_MODEL] as const;

interface Item {
  readonly id: string;
  readonly hash: string;
  readonly score: number | undefined;
  readonly metadata: string;
}

function field(value: unknown, name: string): unknown {
  return typeof value === "object" && value !== null ? Reflect.get(value, name) : undefined;
}

function isScalar(value: unknown): value is IdLike {
  return typeof value === "string" || typeof value === "number" || typeof value === "bigint";
}

/** LF, CR, VT, FF, FS, GS, RS, NEL, U+2028 and U+2029. */
const LINE_BREAKS = [
  "\n",
  "\r",
  "\v",
  "\f",
  "\u001c",
  "\u001d",
  "\u001e",
  "\u0085",
  "\u2028",
  "\u2029",
];

/** An entry that cannot be read keeps its place in the lists. */
const UNREADABLE: Item = { id: "", hash: "", score: undefined, metadata: "{}" };

/** A bare string or number is an id, unless it reads as text: then only its hash leaves. */
function bare(value: IdLike): Item {
  const isText =
    typeof value === "string" &&
    (LINE_BREAKS.some((c) => value.includes(c)) || codePointLength(value) > MAX_VALUE_LENGTH);
  if (isText) {
    warnOnce(
      "selection:text",
      `ctxflow: selection got a string that has a line break or more than ${String(MAX_VALUE_LENGTH)} characters: it is taken as text, so only its hash is sent. Pass key to give these items an id.`,
    );
  }
  return {
    id: isText ? "" : asId(value),
    hash: isText ? (textHash(value) ?? "") : "",
    score: undefined,
    metadata: "{}",
  };
}

/** A source key as text: a string, or a number. */
function sourceKey(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : asId(value);
}

/** The node of a `{ node, score }` wrapper, else the item. */
function content(item: unknown): unknown {
  const node = field(item, "node");
  return typeof node === "object" && node !== null ? node : item;
}

/** A `[document, score]` pair, as LangChain's `similaritySearchWithScore` returns: an item. */
function isPair(entry: unknown): entry is readonly [unknown, number] {
  return (
    Array.isArray(entry) &&
    entry.length === 2 &&
    typeof entry[1] === "number" &&
    !Array.isArray(entry[0])
  );
}

/** What an entry is read from: the document of a pair, else the entry. */
function member(entry: unknown): unknown {
  return isPair(entry) ? entry[0] : entry;
}

function finite(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

/** `key` receives the entry as the app gave it; a pair takes its score from its second member. */
function describe<T>(item: T, key: SelectionOptions<T>["key"]): Item {
  const described = readItem(member(item), key === undefined ? undefined : () => key(item));
  return isPair(item) ? { ...described, score: finite(item[1]) } : described;
}

function readItem(item: unknown, keyed: (() => unknown) | undefined): Item {
  if (item === null || item === undefined || typeof item === "boolean") return UNREADABLE;
  if (keyed === undefined && isScalar(item)) return bare(item);
  const source = content(item);
  let id = asId(keyed === undefined ? item : keyed());
  for (const name of keyed === undefined ? ID_FIELDS : []) {
    if (id !== "") break;
    id = asId(field(source, name));
  }
  // With `key` a bare string is the text of the item: `key` replaces only the id. A blank field is no text.
  // The fields are read one by one, up to the first with content.
  let hash = typeof item === "string" ? textHash(item) : null;
  for (const name of TEXT_FIELDS) {
    if (hash !== null) break;
    const text = field(source, name);
    if (typeof text === "string") hash = textHash(text);
  }
  const score = field(item, "score");
  const metadata = field(source, "metadata");
  const sourceKeys: Record<string, string> = {};
  for (const name of SOURCE_KEYS) {
    const value = sourceKey(field(metadata, name));
    if (value !== "") sourceKeys[name] = value;
  }
  return {
    id,
    hash: hash ?? "",
    score: finite(score),
    metadata: JSON.stringify(sourceKeys),
  };
}

/** How to read what the step received and what it passes on. */
class Reader<T> {
  private readonly byScalar = new Map<unknown, Item>();
  private readonly byId = new Map<string, Item>();
  /** To find an object that is passed on as its text. */
  private readonly byHash = new Map<string, Item>();
  /** Whether the step received items and no bare string or number among them. */
  private receivedObjects = false;
  /** A value was received and is not a list of items: an unmatched string may be its text. */
  unread = false;

  constructor(
    private readonly name: string,
    private readonly key: SelectionOptions<T>["key"],
  ) {}

  receive(items: readonly T[]): Item[] {
    this.receivedObjects = items.length > 0;
    return this.each(items, (read) => {
      const item = read();
      if (item === undefined) return UNREADABLE;
      const data = member(item);
      if (isScalar(data)) this.receivedObjects = false;
      // Read on its own: an item that cannot be read is still found by `keep()`, as an empty entry.
      const described = safely(this.name, () => describe(item, this.key), UNREADABLE);
      if (isScalar(data)) this.byScalar.set(data, described);
      if (described.id !== "") this.byId.set(described.id, described);
      if (described.hash !== "") this.byHash.set(described.hash, described);
      return described;
    });
  }

  passed(entries: readonly T[]): Item[] {
    return this.each(entries, (read) => {
      const entry = read();
      return entry === undefined ? UNREADABLE : this.kept(entry);
    });
  }

  /** One entry per position, holes too. The element itself is read inside the guard. */
  private each(list: readonly T[], entry: (read: () => T | undefined) => Item): Item[] {
    return Array.from({ length: list.length }, (_, index) =>
      safely(this.name, () => entry(() => list[index]), UNREADABLE),
    );
  }

  /**
   * A received scalar or the id of a received item stands for that item. After receiving objects,
   * another string stands for the item with that text and never leaves as an id, and a number is an
   * id. The same for a string, without `key`, when what was received could not be read. Otherwise it
   * is an item like the received ones.
   */
  private kept(entry: T): Item {
    // A pair is its first member plus a score.
    if (!isPair(entry)) return this.matched(entry, entry);
    return { ...this.matched(entry[0], entry), score: finite(entry[1]) };
  }

  /** `data` is what `entry` is read from; `key` receives `entry`, as the app gave it. */
  private matched(data: unknown, entry: T): Item {
    const keyed = this.key;
    const id = keyed === undefined ? undefined : () => keyed(entry);
    if (!isScalar(data)) return readItem(data, id);
    const match = this.byScalar.get(data) ?? this.byId.get(asId(data));
    if (match !== undefined) return match;
    const mayBeText =
      this.receivedObjects || (this.unread && keyed === undefined && typeof data === "string");
    if (!mayBeText) return readItem(data, id);
    if (typeof data !== "string") return bare(data);
    const hash = textHash(data) ?? "";
    return this.byHash.get(hash) ?? { id: "", hash, score: undefined, metadata: "{}" };
  }
}

/**
 * Whether `list` holds more than items: it has a list other than a pair among its entries, or it is
 * itself one pair of an object and its score.
 */
function holdsMore(list: readonly unknown[]): boolean {
  const holds = (test: () => boolean): boolean => {
    try {
      return test();
    } catch {
      return false; // read again as an entry, which warns and keeps its place
    }
  };
  return (
    holds(() => isPair(list) && typeof list[0] === "object" && list[0] !== null) ||
    Array.from({ length: list.length }, (_, index) => index).some((index) =>
      holds(() => {
        const entry = list[index];
        return Array.isArray(entry) && !isPair(entry);
      }),
    )
  );
}

interface ListKeys {
  readonly ids: string;
  readonly hashes: string;
  readonly scores: string;
  readonly metadata: string;
}

const INPUT_KEYS: ListKeys = {
  ids: SELECTION_INPUT_IDS,
  hashes: SELECTION_INPUT_HASHES,
  scores: SELECTION_INPUT_SCORES,
  metadata: SELECTION_INPUT_METADATA,
};
const KEPT_KEYS: ListKeys = {
  ids: RETRIEVAL_ITEM_IDS,
  hashes: RETRIEVAL_ITEM_HASHES,
  scores: RETRIEVAL_ITEM_SCORES,
  metadata: RETRIEVAL_ITEM_METADATA,
};

/** The parallel lists of `items`. The scores only when every item has one: a list cannot hold a gap. */
function lists(keys: ListKeys, items: readonly Item[]): Attributes {
  const scores = items.flatMap((i) => (i.score === undefined ? [] : [i.score]));
  return {
    [keys.ids]: items.map((i) => i.id),
    [keys.hashes]: items.map((i) => i.hash),
    [keys.metadata]: items.map((i) => i.metadata),
    ...(scores.length > 0 && scores.length === items.length ? { [keys.scores]: scores } : {}),
  };
}

/** Run `read`, and warn instead of throwing: a failure of ours never breaks the step of the app. */
function safely<R>(name: string, read: () => R, fallback: R): R {
  try {
    return read();
  } catch (error) {
    warnOnce(
      "selection:failed",
      `ctxflow: selection ${name} could not read an item, so it is sent with no id and no hash: ${error instanceof Error ? error.message : typeof error}`,
    );
    return fallback;
  }
}

/** The span of one run of a selection step: what it received at start, what it kept at the end. */
class Run<T> {
  private readonly reader: Reader<T>;
  private readonly kept: Item[] = [];
  private declared = false;
  private notList = false;
  /** The kept list itself could not be read; `safely` has warned. */
  private unreadable = false;

  constructor(
    private readonly name: string,
    private readonly options: SelectionOptions<T>,
  ) {
    this.reader = new Reader<T>(name, options.key);
  }

  /** Run `block` in the span; what was kept goes on it when the block is done without an error. */
  start<R>(received: unknown, block: (span: Span) => R): R {
    const { reason, source } = this.options;
    const attributes: Attributes = {
      [TOOL_KIND]: ToolKind.SELECT,
      [SELECTION_NAME]: this.name,
      ...(reason === undefined ? {} : { [SELECTION_REASON]: reason }),
      ...(source === undefined ? {} : { [DATA_SOURCE]: source }),
      ...this.inputAttributes(received),
    };
    return trace
      .getTracer("@ctxflow/otel", VERSION)
      .startActiveSpan(RETRIEVAL_SELECT_SPAN, { kind: SpanKind.INTERNAL, attributes }, (span) =>
        runInSpan(
          span,
          block,
          (failed) => {
            if (!failed) this.finish(span);
          },
          setErrorType,
        ),
      );
  }

  private inputAttributes(received: unknown): Attributes {
    return safely(
      this.name,
      () => {
        this.reader.unread = received !== undefined && received !== null;
        if (!Array.isArray(received) || holdsMore(received)) {
          warnOnce(
            "selection:input",
            `ctxflow: selection ${this.name} did not receive a list of items, so no input items are sent. A step that returns more than its items: use selectionSpan() and keep().`,
          );
          return {};
        }
        const items: readonly T[] = received;
        const described = this.reader.receive(items);
        this.reader.unread = false;
        return lists(INPUT_KEYS, described);
      },
      {},
    );
  }

  keep(kept: unknown): void {
    this.declared = true;
    const added = safely(
      this.name,
      () => {
        if (!Array.isArray(kept) || holdsMore(kept)) {
          this.notList = true;
          return [];
        }
        const entries: readonly T[] = kept;
        return this.reader.passed(entries);
      },
      undefined,
    );
    if (added === undefined) this.unreadable = true;
    else for (const item of added) this.kept.push(item);
  }

  private finish(span: Span): void {
    if (this.unreadable) return;
    if (!this.declared || this.notList) {
      warnOnce(
        "selection:kept",
        `ctxflow: selection ${this.name} did not say what it kept (no list was returned or passed to keep()), so no item ids are sent. A step that returns more than its items: use selectionSpan() and keep().`,
      );
      return;
    }
    const attributes = lists(KEPT_KEYS, this.kept);
    attributes[RETRIEVAL_ITEM_VERIFIABLE] = this.kept.map((i) => i.id !== "" || i.hash !== "");
    span.setAttributes(attributes);
  }
}

function checkedOptions<T>(options: SelectionOptions<T>): SelectionOptions<T> {
  if (options.reason !== undefined) checked("reason", options.reason);
  if (options.source !== undefined) checked("source", options.source);
  return options;
}

/** Whether `value` is a promise or another thenable. */
function isThenable(value: unknown): value is PromiseLike<unknown> {
  return typeof field(value, "then") === "function";
}

/**
 * Wrap a step that receives a list as its first argument and returns the items it passes on: each
 * call is one `retrieval.select` span (`ctxflow.tool.kind` `select`, `ctxflow.selection.name`), with
 * the ids, text hashes, scores and source keys of what it received and of what it returned (or
 * resolved to). Text is only hashed, never sent. The wrapped function keeps its type, `this`,
 * arguments and result, and stays synchronous if `fn` is. An error of `fn` marks the span and
 * propagates unchanged, with no item ids. `name`, `reason` and `source` are non-empty, trimmed, at
 * most 256 characters (`TypeError` otherwise).
 */
export function selection<F extends (...args: never[]) => unknown>(name: string, fn: F): F;
export function selection<F extends (...args: never[]) => unknown>(
  name: string,
  options: SelectionOptions<ItemOf<F>>,
  fn: F,
): F;
export function selection<F extends (...args: never[]) => unknown>(
  name: string,
  a: SelectionOptions<ItemOf<F>> | F,
  b?: F,
): F {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("selection() needs a function to wrap");
  const stepName = checked("name", name);
  checkedOptions(options);
  return new Proxy(fn, {
    apply(target, thisArg: unknown, args: unknown[]): unknown {
      const run = new Run<ItemOf<F>>(stepName, options);
      return run.start(args[0], () => {
        const result: unknown = Reflect.apply(target, thisArg, args);
        const done = (value: unknown): unknown => {
          run.keep(value);
          return value;
        };
        return isThenable(result) ? result.then(done) : done(result);
      });
    },
  });
}

/**
 * Run `block` as a selection step over `options.items`: the same span as `selection()`, for a step
 * that is not one function call. The block says what it passes on with `step.keep(...)`; without it
 * no item ids are sent. The span ends when the block is done (or its promise settles).
 */
export function selectionSpan<T, R>(
  name: string,
  options: SelectionSpanOptions<T>,
  block: (step: SelectionStep<T>) => R,
): R {
  const run = new Run<T>(checked("name", name), checkedOptions(options));
  return run.start(options.items, (span) =>
    block({
      span,
      keep: (kept) => {
        run.keep(kept);
      },
    }),
  );
}
