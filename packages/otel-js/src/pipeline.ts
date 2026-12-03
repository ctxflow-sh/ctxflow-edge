/** `pipeline()`, `step()` and `artifact()`: named steps with artifacts in and out (docs/sdk-spec.md, section 4.8). */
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
import { MAX_VALUE_LENGTH, codePointLength } from "./identity.js";
import { runInSpan } from "./span-block.js";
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

export interface StepOptions {
  inputs?: readonly StepValue[];
  /** Attempt of the step, an integer from 1. Written only if you pass it; the SDK does not count retries. */
  attempt?: number;
}

export interface PipelineOptions {
  name?: string;
  parent?: string;
}

/** A running step: `span` is its span; `output` declares an output and what it derives from. */
export interface Step {
  readonly span: Span;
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

/**
 * Run `fn` as the step `name`: a span `step <name>` that is current inside. Its `inputs` go on the
 * span when it starts; the outputs (`s.output(...)`) and what they derive from go on it when it
 * ends, also with an error. An error marks the span (the message is the description) and is
 * rethrown. If `fn` returns a promise, the step ends when it settles. A bad argument is an error
 * here, where the call is written; `s.output()` after the step ended is an error too.
 */
export function step<T>(name: string, fn: (s: Step) => T): T;
export function step<T>(name: string, options: StepOptions, fn: (s: Step) => T): T;
export function step<T>(name: string, a: StepOptions | ((s: Step) => T), b?: (s: Step) => T): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("step() needs a function to run");
  const stepName = checked("name", name);
  const attempt = checkAttempt(options.attempt);
  const ledger = new Ledger(options.inputs ?? []);
  const span = trace.getTracer("@ctxflow/otel", VERSION).startSpan(
    STEP_SPAN_FMT.replace("{name}", () => stepName),
    {
      kind: SpanKind.INTERNAL,
      attributes: attributesOf(stepName, attempt, ledger, MAX_STEP_ITEMS),
    },
  );
  let ended = false;
  const running: Step = {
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
  return context.with(trace.setSpan(context.active(), span), () =>
    runInSpan(span, () => fn(running), end),
  );
}

/**
 * The context with the pipeline in its baggage. Throws `TypeError` naming the invalid argument.
 * The parent is `options.parent` if given, else the pipeline id of the context when it is
 * another one, else none. The same id reopens that pipeline: it keeps its parent and name unless
 * they are passed. The name is kept only with the same id.
 */
export function pipelineContext(
  id: string,
  options: PipelineOptions = {},
  base: Context = context.active(),
): Context {
  const pipelineId = checked("pipeline_id", id);
  const name = options.name === undefined ? undefined : checked("name", options.name);
  const parent = options.parent === undefined ? undefined : checked("parent", options.parent);
  if (parent === pipelineId) throw new TypeError("parent must differ from pipeline_id");
  let baggage = propagation.getBaggage(base) ?? propagation.createBaggage();
  const previous = baggage.getEntry(PIPELINE_ID)?.value;
  const same = previous === pipelineId;
  baggage = baggage.setEntry(PIPELINE_ID, { value: pipelineId });
  if (name !== undefined) baggage = baggage.setEntry(PIPELINE_NAME, { value: name });
  else if (!same) baggage = baggage.removeEntry(PIPELINE_NAME);
  if (parent !== undefined) baggage = baggage.setEntry(PIPELINE_PARENT_ID, { value: parent });
  else if (!same && previous !== undefined) {
    baggage = baggage.setEntry(PIPELINE_PARENT_ID, { value: previous });
  } else if (!same) baggage = baggage.removeEntry(PIPELINE_PARENT_ID);
  return propagation.setBaggage(base, baggage);
}

/**
 * Run `fn` with the pipeline id (and name and parent) in the baggage: `IdentityProcessor` copies
 * them to the spans started inside (also after an `await`) and the baggage propagator carries
 * them to other services. Nests: see `pipelineContext` for the parent and the name. The name is a
 * job name (low cardinality), never user text: it travels in the baggage.
 */
export function pipeline<T>(id: string, fn: () => T): T;
export function pipeline<T>(id: string, options: PipelineOptions, fn: () => T): T;
export function pipeline<T>(id: string, a: PipelineOptions | (() => T), b?: () => T): T {
  const [options, fn] = typeof a === "function" ? [{}, a] : [a, b];
  if (fn === undefined) throw new TypeError("pipeline() needs a function to run");
  return context.with(pipelineContext(id, options), fn);
}
