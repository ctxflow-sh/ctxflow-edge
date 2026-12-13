/** `pipeline()` and `artifact()`: the pipeline mark, and the step span with artifacts in and out (docs/sdk-spec.md, section 4.8). */
import {
  context,
  diag,
  propagation,
  SpanKind,
  trace,
  type Attributes,
  type Context,
  type Span,
} from "@opentelemetry/api";
import {
  ArtifactBasis,
  PIPELINE_ID,
  PIPELINE_NAME,
  PIPELINE_PARENT_ID,
  STEP_ATTEMPT,
  STEP_INPUT_BASIS,
  STEP_INPUT_HASHES,
  STEP_INPUT_IDS,
  STEP_INPUT_KINDS,
  STEP_NAME,
  STEP_OUTPUT_BASIS,
  STEP_OUTPUT_DERIVED_COUNTS,
  STEP_OUTPUT_DERIVED_FROM,
  STEP_OUTPUT_HASHES,
  STEP_OUTPUT_IDS,
  STEP_OUTPUT_KINDS,
  STEP_SPAN_FMT,
  STEP_TRUNCATED,
} from "@ctxflow/semconv";
import { checked } from "./conversation.js";
import { contentHash, sourceHash } from "./hash.js";
import {
  MAX_VALUE_LENGTH,
  PIPELINE_CONTEXT_KEY,
  PIPELINE_USE_KEY,
  codePointLength,
  currentPipeline,
  pipelineAttributes,
  blockUse,
  type PipelineMark,
} from "./identity.js";
import { markActiveSpan, warnOnce, warnUnmarked } from "./active-span.js";
import { runInSpan, runMarked } from "./span-block.js";
import { VERSION } from "./version.js";

/** Items per list of a step. A larger `maxItems` (up to `LIST_ITEMS_LIMIT`, the receiver's limit) is the caller's risk: a batch over 5 MiB is refused as a whole. */
export const MAX_STEP_ITEMS = 2_000;
export const LIST_ITEMS_LIMIT = 10_000;
const MAX_ARTIFACT_ID_LENGTH = 1024;
const INT64_MIN = -(2n ** 63n);
const INT64_MAX = 2n ** 63n - 1n;
const KIND = /^[a-z][a-z0-9_.-]{0,63}$/;

/** A thing a step takes or makes, declared by the application. Build it with `artifact()`. */
export type Artifact = ArtifactValue;

class ArtifactValue {
  // A private field makes the type nominal: only `artifact()` constructs one.
  readonly #brand = true;
  constructor(
    readonly kind: string,
    readonly id: string,
    readonly hash: string | undefined,
  ) {}
  static is(value: unknown): value is ArtifactValue {
    return typeof value === "object" && value !== null && #brand in value;
  }
}

/** What a step takes or makes: a plain value (text, integer, bytes) or an artifact. */
export type StepValue = string | number | bigint | Uint8Array | Artifact;

export interface StepOutput {
  readonly value: StepValue;
  /** Inputs the output derives from; absent: every input. */
  readonly derivedFrom?: readonly StepValue[];
}

export interface PipelineOptions {
  /** Name of the pipeline: a job name (low cardinality), never user text. */
  name?: string;
  /** Id of the parent pipeline. Default: the enclosing `pipeline` block of this process. */
  parent?: string;
  /** Makes the block a step: it opens the span `step <step>`, which carries the step attributes. Without it the block opens no span. */
  step?: string;
  /** Inputs of the step. Needs `step`. */
  inputs?: readonly StepValue[];
  /** Attempt of the step, an integer from 1. Needs `step`. Written only if you pass it; the SDK does not count retries. */
  attempt?: number;
  /**
   * Put the pipeline keys in the baggage (default `false`). By default the mark is in the
   * process-local context only: the `IdentityProcessor` puts it on the spans of this process, and it
   * goes to the backend with the spans. With `true` the baggage propagator also sends it to other
   * services in plain headers: every downstream service sees it, third parties too.
   */
  propagate?: boolean;
}

/**
 * A running pipeline block: `span` is the step span (`undefined` in a block without `step`, which
 * opens none); `output` declares an output of the step and what it derives from.
 */
export interface PipelineRun {
  readonly span: Span | undefined;
  output(value: StepValue, options?: { derivedFrom?: readonly StepValue[] }): void;
}

function isArtifact(value: unknown): value is Artifact {
  return ArtifactValue.is(value);
}

function intId(name: string, value: number | bigint): string {
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) throw new TypeError(`${name} must be an integer`);
    return String(value);
  }
  if (value < INT64_MIN || value > INT64_MAX) {
    throw new RangeError(`${name} is an integer outside the int64 range`);
  }
  return value.toString();
}

function artifactId(id: unknown): string {
  if (typeof id === "number" || typeof id === "bigint") return intId("id", id);
  if (typeof id !== "string" || id === "") {
    throw new TypeError("id must be non-empty text or an integer");
  }
  if (codePointLength(id) > MAX_ARTIFACT_ID_LENGTH) {
    throw new TypeError(`id is longer than ${String(MAX_ARTIFACT_ID_LENGTH)} characters`);
  }
  return id;
}

function artifactHash(hash: unknown): string | undefined {
  if (hash === undefined || hash === null) return undefined;
  if (typeof hash !== "string" || hash === "" || codePointLength(hash) > MAX_VALUE_LENGTH) {
    throw new TypeError(
      `hash must be non-empty text of at most ${String(MAX_VALUE_LENGTH)} characters`,
    );
  }
  return hash;
}

/**
 * An artifact: `kind` (`[a-z][a-z0-9_.-]{0,63}`), `id` (text up to 1024 characters, or an
 * integer) and an optional `hash` (its version). A bad argument is an error that names it.
 */
export function artifact(
  kind: string,
  id: string | number | bigint,
  options: { hash?: string } = {},
): Artifact {
  if (typeof kind !== "string" || !KIND.test(kind)) {
    throw new TypeError("kind must match [a-z][a-z0-9_.-]{0,63}");
  }
  return new ArtifactValue(kind, artifactId(id), artifactHash(options.hash));
}

function textId(value: string, name: string): [string, ArtifactBasis] {
  if (value === "") throw new TypeError(`${name} is empty text`);
  if (codePointLength(value) <= MAX_VALUE_LENGTH) return [value, ArtifactBasis.VALUE];
  const digest = contentHash(value);
  if (digest === null) throw new TypeError(`${name} is text with nothing left after normalization`);
  return [digest, ArtifactBasis.VALUE_HASH];
}

function plain(value: unknown, name: string): [string, ArtifactBasis] {
  if (typeof value === "string") return textId(value, name);
  if (typeof value === "number" || typeof value === "bigint") {
    return [intId(name, value), ArtifactBasis.VALUE];
  }
  if (value instanceof Uint8Array) {
    if (value.length === 0) throw new TypeError(`${name} is empty bytes`);
    return [sourceHash(value), ArtifactBasis.VALUE_HASH];
  }
  throw new TypeError(`${name} must be text, an integer or bytes`);
}

/**
 * The `[id, basis]` of a value a step takes or makes: short text and integers are their own id,
 * long text is its `contentHash`, bytes their `sourceHash`; an artifact keeps its id. Anything
 * else is an error that starts with `value`.
 */
export function plainValueId(value: unknown): [string, ArtifactBasis] {
  return isArtifact(value) ? [value.id, ArtifactBasis.DECLARED] : plain(value, "value");
}

interface Ref {
  readonly kind: string;
  readonly id: string;
  readonly hash: string;
  readonly basis: ArtifactBasis;
}

interface Out {
  readonly ref: Ref;
  /** Positions in the inputs; `undefined`: every input. */
  derived: number[] | undefined;
}

function refOf(value: unknown, name: string): Ref {
  if (isArtifact(value)) {
    return {
      kind: value.kind,
      id: value.id,
      hash: value.hash ?? "",
      basis: ArtifactBasis.DECLARED,
    };
  }
  const [id, basis] = plain(value, name);
  return { kind: "", id, hash: "", basis };
}

function keyOf(ref: Ref): string {
  return JSON.stringify([ref.kind, ref.id]);
}

function listOf(value: unknown, name: string): readonly unknown[] {
  if (!Array.isArray(value)) throw new TypeError(`${name} must be a list`);
  return value;
}

/** The inputs of a step and the outputs declared so far, with the rules of identity. */
class Ledger {
  readonly inputs: Ref[] = [];
  readonly outputs: Out[] = [];
  private readonly positions = new Map<string, number>();
  private readonly byKey = new Map<string, Out>();

  constructor(inputs: unknown) {
    for (const value of listOf(inputs, "inputs")) {
      const ref = refOf(value, "inputs");
      const seen = this.positions.get(keyOf(ref));
      if (seen === undefined) {
        this.positions.set(keyOf(ref), this.inputs.length);
        this.inputs.push(ref);
      } else if (this.inputs[seen]?.hash !== ref.hash) {
        throw new TypeError("inputs has the same artifact twice with another hash");
      }
    }
  }

  private derive(derivedFrom: unknown): number[] | undefined {
    if (derivedFrom === undefined || derivedFrom === null) return undefined;
    const values = listOf(derivedFrom, "derived_from");
    if (values.length === 0) {
      throw new TypeError("derived_from is empty: leave it out to derive from every input");
    }
    const positions: number[] = [];
    for (const value of values) {
      const position = this.positions.get(keyOf(refOf(value, "derived_from")));
      if (position === undefined) {
        throw new TypeError("derived_from names a value that is not an input of the step");
      }
      if (!positions.includes(position)) positions.push(position);
    }
    return positions;
  }

  /** Declare an output. A repeated output merges its derivation into the first one. */
  addOutput(value: unknown, derivedFrom: unknown): void {
    const ref = refOf(value, "value");
    const derived = this.derive(derivedFrom);
    const seen = this.byKey.get(keyOf(ref));
    if (seen === undefined) {
      const out = { ref, derived };
      this.byKey.set(keyOf(ref), out);
      this.outputs.push(out);
    } else if (seen.ref.hash !== ref.hash) {
      throw new TypeError("value is the same artifact as an output with another hash");
    } else if (seen.derived === undefined || derived === undefined) {
      seen.derived = undefined;
    } else {
      const known = seen.derived;
      seen.derived = [...known, ...derived.filter((p) => !known.includes(p))];
    }
  }
}

interface ListKeys {
  readonly ids: string;
  readonly kinds: string;
  readonly hashes: string;
  readonly basis: string;
}

const INPUT_KEYS: ListKeys = {
  ids: STEP_INPUT_IDS,
  kinds: STEP_INPUT_KINDS,
  hashes: STEP_INPUT_HASHES,
  basis: STEP_INPUT_BASIS,
};
const OUTPUT_KEYS: ListKeys = {
  ids: STEP_OUTPUT_IDS,
  kinds: STEP_OUTPUT_KINDS,
  hashes: STEP_OUTPUT_HASHES,
  basis: STEP_OUTPUT_BASIS,
};
const OUTPUT_ATTRIBUTES: ReadonlySet<string> = new Set([
  OUTPUT_KEYS.ids,
  OUTPUT_KEYS.kinds,
  OUTPUT_KEYS.hashes,
  OUTPUT_KEYS.basis,
  STEP_OUTPUT_DERIVED_COUNTS,
  STEP_OUTPUT_DERIVED_FROM,
  STEP_TRUNCATED,
]);

/** The parallel lists of inputs or outputs; none for an empty list. */
function lists(keys: ListKeys, refs: readonly Ref[]): Attributes {
  if (refs.length === 0) return {};
  const attrs: Attributes = { [keys.ids]: refs.map((r) => r.id) };
  if (refs.some((r) => r.kind !== "")) attrs[keys.kinds] = refs.map((r) => r.kind);
  if (refs.some((r) => r.hash !== "")) attrs[keys.hashes] = refs.map((r) => r.hash);
  attrs[keys.basis] = refs.map((r) => r.basis);
  return attrs;
}

/** Whether the output and its whole explicit derivation fit in the lists. */
function fits(output: Out, kept: readonly Out[], inputs: number, maxItems: number): boolean {
  const derived = output.derived ?? [];
  const used = kept.reduce((sum, o) => sum + (o.derived?.length ?? 0), 0);
  return (
    kept.length < maxItems && used + derived.length <= maxItems && derived.every((p) => p < inputs)
  );
}

function outputAttributes(
  outputs: readonly Out[],
  inputs: number,
  maxItems: number,
): { attrs: Attributes; cut: boolean } {
  const kept: Out[] = [];
  for (const output of outputs) {
    if (!fits(output, kept, inputs, maxItems)) break;
    kept.push(output);
  }
  const attrs = lists(
    OUTPUT_KEYS,
    kept.map((o) => o.ref),
  );
  const counts = kept.map((o) => o.derived?.length ?? 0);
  if (counts.some((count) => count > 0)) {
    attrs[STEP_OUTPUT_DERIVED_COUNTS] = counts;
    attrs[STEP_OUTPUT_DERIVED_FROM] = kept.flatMap((o) => o.derived ?? []);
  }
  return { attrs, cut: kept.length < outputs.length };
}

function attributesOf(
  name: string,
  attempt: number | undefined,
  ledger: Ledger,
  maxItems: number,
): Attributes {
  const attrs: Attributes = { [STEP_NAME]: name };
  if (attempt !== undefined) attrs[STEP_ATTEMPT] = attempt;
  const keptInputs = ledger.inputs.slice(0, maxItems);
  Object.assign(attrs, lists(INPUT_KEYS, keptInputs));
  const { attrs: outputs, cut } = outputAttributes(ledger.outputs, keptInputs.length, maxItems);
  Object.assign(attrs, outputs);
  if (cut || ledger.inputs.length > maxItems) attrs[STEP_TRUNCATED] = true;
  return attrs;
}

function checkAttempt(attempt: unknown): number | undefined {
  if (attempt === undefined || attempt === null) return undefined;
  if (typeof attempt !== "number" || !Number.isSafeInteger(attempt) || attempt < 1) {
    throw new TypeError("attempt must be an integer >= 1");
  }
  return attempt;
}

function checkMaxItems(maxItems: unknown): number {
  if (typeof maxItems !== "number" || !Number.isInteger(maxItems)) {
    throw new TypeError("max_items must be an integer");
  }
  if (maxItems < 1 || maxItems > LIST_ITEMS_LIMIT) {
    throw new RangeError(`max_items must be between 1 and ${String(LIST_ITEMS_LIMIT)}`);
  }
  return maxItems;
}

/**
 * The C8 attributes of a step: `inputs` and `outputs` as `{ value, derivedFrom }`, pure (same
 * output as the Python `step_attributes`). `derivedFrom` is absent (all inputs) or a non-empty
 * list of inputs. A list over `maxItems` is cut and `ctxflow.step.truncated` set; an output goes
 * with its whole derivation or not at all. A bad value is an error that starts with the argument name.
 */
export function stepAttributes(
  name: string,
  inputs: readonly StepValue[],
  outputs: readonly StepOutput[],
  options: { attempt?: number; maxItems?: number } = {},
): Attributes {
  const ledger = new Ledger(inputs);
  for (const output of outputs) ledger.addOutput(output.value, output.derivedFrom);
  return attributesOf(
    checked("name", name),
    checkAttempt(options.attempt),
    ledger,
    checkMaxItems(options.maxItems ?? MAX_STEP_ITEMS),
  );
}

function checkedPipeline(id: string, options: PipelineOptions): PipelineMark {
  const pipelineId = checked("pipeline_id", id);
  const name = options.name === undefined ? undefined : checked("name", options.name);
  const parent = options.parent === undefined ? undefined : checked("parent", options.parent);
  if (parent === pipelineId) throw new TypeError("parent must differ from pipeline_id");
  return { id: pipelineId, name, parent };
}

/** The `(id, name, parent)` of the pipeline around `base`: the enclosing block of this process, else the baggage (a pipeline an upstream service sent). */
function enclosing(base: Context): {
  id?: string | undefined;
  name?: string | undefined;
  parent?: string | undefined;
} {
  const local = currentPipeline(base);
  if (local !== undefined) return local;
  const baggage = propagation.getBaggage(base);
  return {
    id: baggage?.getEntry(PIPELINE_ID)?.value,
    name: baggage?.getEntry(PIPELINE_NAME)?.value,
    parent: baggage?.getEntry(PIPELINE_PARENT_ID)?.value,
  };
}

/** The mark of the block given the pipeline around it: the parent is `parent` if given, else the pipeline around when it is another one. */
function resolvedPipeline(mark: PipelineMark, base: Context): PipelineMark {
  const outer = enclosing(base);
  const same = outer.id === mark.id;
  return {
    id: mark.id,
    name: mark.name ?? (same ? outer.name : undefined),
    parent: mark.parent ?? (same ? outer.parent : outer.id),
  };
}

function markedContext(mark: PipelineMark, base: Context, propagate: boolean): Context {
  let ctx = base.setValue(PIPELINE_CONTEXT_KEY, mark);
  let baggage = propagation.getBaggage(ctx) ?? propagation.createBaggage();
  // Without `propagate` the block does not inherit the outer pipeline either: it drops its keys.
  baggage = propagate
    ? baggage.setEntry(PIPELINE_ID, { value: mark.id })
    : baggage.removeEntry(PIPELINE_ID);
  for (const [key, value] of [
    [PIPELINE_NAME, mark.name],
    [PIPELINE_PARENT_ID, mark.parent],
  ] as const) {
    baggage =
      !propagate || value === undefined
        ? baggage.removeEntry(key)
        : baggage.setEntry(key, { value });
  }
  ctx = propagation.setBaggage(ctx, baggage);
  return ctx;
}

/**
 * The context with the pipeline in its baggage and in the local context key. Throws `TypeError`
 * naming the invalid argument. The parent is `options.parent` if given, else the pipeline id around
 * `base` when it is another one, else none. The same id reopens that pipeline: it keeps its parent
 * and name unless they are passed. The name is kept only with the same id.
 */
export function pipelineContext(
  id: string,
  options: PipelineOptions = {},
  base: Context = context.active(),
): Context {
  return markedContext(
    resolvedPipeline(checkedPipeline(id, options), base),
    base,
    options.propagate === true,
  );
}

/**
 * Run `fn` with the spans started inside marked with the pipeline: `ctxflow.pipeline.id` and, when
 * there are, the name and the parent. Without `options.step` it opens no span: the span active at
 * the call gets the same marks, unless it already belongs to another pipeline (first mark wins),
 * and a block that marks no span at all logs one `diag.warn` per process. With `options.step`
 * it opens the step span `step <step>` (kind INTERNAL, current inside), which also carries the step
 * attributes; without an active span it starts a trace. `options.inputs` go on the step span when
 * it starts; `run.output(...)` declares the outputs and what they derive from, which go on it when
 * it ends, also with an error. An error marks the step span (the message is the description) and
 * is rethrown; in a block without a step it is rethrown unchanged. If `fn` returns a promise, the
 * step span ends when it settles. A bad argument is an error here, where the call is written
 * (`inputs` and `attempt` need a step); `run.output()` after the step ended is an error too.
 *
 * The parent is `options.parent`, else the id of the enclosing `pipeline` block of this process
 * when it is another one. The same id reopens that pipeline: it keeps its parent and name unless
 * they are passed. The name is a job name (low cardinality), never user text: it may travel in the
 * baggage.
 *
 * By default the keys are in the process-local context only (this process's spans carry them, the
 * baggage does not) and the block drops the outer pipeline keys from the baggage. With
 * `propagate: true` they are also in the baggage, which the propagator sends in plain headers to
 * every service called (third parties too). Either way `dataWriteSpan` inside the block writes the
 * id, name and parent of the local mark. An error in a block without `step` is recorded on the
 * active span, if any (no span is opened), with `ctxflow.pipeline.id` (and the name, if set) on the
 * exception event, and rethrown.
 */
export function pipeline<T>(id: string, fn: (run: PipelineRun) => T): T;
export function pipeline<T>(id: string, options: PipelineOptions, fn: (run: PipelineRun) => T): T;
export function pipeline<T>(
  id: string,
  a: PipelineOptions | ((run: PipelineRun) => T),
  b?: (run: PipelineRun) => T,
): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("pipeline() needs a function to run");
  const stepName = options.step === undefined ? undefined : checked("step", options.step);
  if (stepName === undefined && (options.attempt !== undefined || options.inputs?.length)) {
    throw new TypeError("inputs and attempt need a step");
  }
  const attempt = checkAttempt(options.attempt);
  const ledger = new Ledger(options.inputs ?? []);
  const base = context.active();
  const mark = resolvedPipeline(checkedPipeline(id, options), base);
  const use = blockUse(PIPELINE_USE_KEY, currentPipeline(base)?.id, mark.id, base);
  const ctx = markedContext(mark, base, options.propagate === true).setValue(PIPELINE_USE_KEY, use);
  if (stepName === undefined) {
    if (markActiveSpan(PIPELINE_ID, mark.id, pipelineAttributes(mark), enclosing(base).id)) {
      use.used = true;
    }
    const running: PipelineRun = {
      span: undefined,
      output() {
        throw new TypeError("output: the pipeline has no step");
      },
    };
    // The error goes to the active span, with the run on the exception event.
    const eventAttributes: Attributes = { [PIPELINE_ID]: mark.id };
    if (mark.name !== undefined) eventAttributes[PIPELINE_NAME] = mark.name;
    return runMarked(
      ctx,
      () => fn(running),
      eventAttributes,
      () => {
        if (!use.used) warnUnmarked("pipeline");
      },
    );
  }
  const attributes: Attributes = { [PIPELINE_ID]: mark.id };
  if (mark.name !== undefined) attributes[PIPELINE_NAME] = mark.name;
  if (mark.parent !== undefined) attributes[PIPELINE_PARENT_ID] = mark.parent;
  return runStep(stepName, attempt, ledger, attributes, ctx, fn);
}

/** Open the step span `step <name>` in `ctx` with `attributes` plus the step ones, and run `fn` in it. */
function runStep<T>(
  stepName: string,
  attempt: number | undefined,
  ledger: Ledger,
  attributes: Attributes,
  ctx: Context,
  fn: (run: PipelineRun) => T,
): T {
  Object.assign(attributes, attributesOf(stepName, attempt, ledger, MAX_STEP_ITEMS));
  const span = trace.getTracer("@ctxflow/otel", VERSION).startSpan(
    STEP_SPAN_FMT.replace("{name}", () => stepName),
    { kind: SpanKind.INTERNAL, attributes },
    ctx,
  );
  let ended = false;
  const running: PipelineRun = {
    span,
    output(value, outputOptions = {}) {
      if (ended) throw new TypeError("output: the step has ended");
      ledger.addOutput(value, outputOptions.derivedFrom);
    },
  };
  const end = (): void => {
    ended = true;
    const attrs = attributesOf(stepName, attempt, ledger, MAX_STEP_ITEMS);
    if (attrs[STEP_TRUNCATED] === true) {
      diag.warn(
        `ctxflow: step ${stepName}: a list reached ${String(MAX_STEP_ITEMS)} items and the rest was left out`,
      );
    }
    span.setAttributes(
      Object.fromEntries(Object.entries(attrs).filter(([key]) => OUTPUT_ATTRIBUTES.has(key))),
    );
  };
  return context.with(trace.setSpan(ctx, span), () => runInSpan(span, () => fn(running), end));
}

/** `id` if it passes the validation of a pipeline id, else `undefined` (an id from the baggage is not trusted). */
function validId(id: string | undefined): string | undefined {
  try {
    return id === undefined ? undefined : checked("pipeline_id", id);
  } catch {
    return undefined;
  }
}

/** `ctx` without the pipeline keys of the baggage, so a step that belongs to no run carries none. */
function withoutPipelineBaggage(ctx: Context): Context {
  const baggage = propagation.getBaggage(ctx);
  if (baggage === undefined) return ctx;
  return propagation.setBaggage(
    ctx,
    baggage.removeEntry(PIPELINE_ID).removeEntry(PIPELINE_NAME).removeEntry(PIPELINE_PARENT_ID),
  );
}

/** The options of `step()`. */
export interface StepOptions {
  /** Inputs of the step. */
  inputs?: readonly StepValue[];
  /** Attempt of the step, an integer from 1. Written only if you pass it. */
  attempt?: number;
  /** Put the pipeline keys in the baggage for the step (default `false`; not inherited from the pipeline around). See `PipelineOptions.propagate`. */
  propagate?: boolean;
}

/**
 * Run `fn` as a step of the pipeline around it: the same span as
 * `pipeline(<that id>, { step: name, ...options }, fn)` (`step <name>`, the step attributes, the
 * `run.output(...)` declarations). The pipeline is the enclosing `pipeline` block of this process,
 * else the one in the baggage. Outside any pipeline the span is still made, with no
 * `ctxflow.pipeline.*` keys, and one `diag.warn` per process says that the step belongs to no run.
 */
export function step<T>(name: string, fn: (run: PipelineRun) => T): T;
export function step<T>(name: string, options: StepOptions, fn: (run: PipelineRun) => T): T;
export function step<T>(
  name: string,
  a: StepOptions | ((run: PipelineRun) => T),
  b?: (run: PipelineRun) => T,
): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("step() needs a function to run");
  const stepName = checked("name", name);
  const base = context.active();
  const outer = validId(enclosing(base).id);
  if (outer !== undefined) return pipeline(outer, { ...options, step: stepName }, fn);
  warnOnce(
    "step:no-pipeline",
    "ctxflow: step opened outside a pipeline: it belongs to no run because there is no pipeline id. Call it inside pipeline(<id>, ...).",
  );
  return runStep(
    stepName,
    checkAttempt(options.attempt),
    new Ledger(options.inputs ?? []),
    {},
    withoutPipelineBaggage(base),
    fn,
  );
}
