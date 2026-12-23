// JavaScript conformance driver: plays one scenario with `init()` and the OTel API.
//
// Usage: `node run.mjs <scenario.json>`. The harness sets the environment (the scenario `env` and
// `OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
// section 7. Needs `npm ci` and `npm run build --workspaces` (the SDK is imported from its dist).
import { Buffer } from "node:buffer";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { DiagLogLevel, diag, trace } from "@opentelemetry/api";
import {
  agentTurn,
  artifact,
  conversation,
  currentTraceId,
  dataWriteSpan,
  init,
  pipeline,
  recordEvaluation,
  score,
  selection,
  selectionSpan,
  step,
  tool,
} from "@ctxflow/otel";

const OI_KIND = "openinference.span.kind";
// Spans start at least 2 ms apart, so the order of their start times survives a 1 ms clock.
const CLOCK_STEP_MS = 2;
// How long the stub refuses connections, and how long the driver waits for it to listen again.
const REFUSED_MS = 1500;
const REFUSED_WAIT_MS = 2000;

// The trace id the last `current_trace_id` step with a trace kept.
let previousTrace;

function retrievalAttributes(step) {
  const attributes = { [OI_KIND]: "RETRIEVER" };
  if ("query" in step) attributes["input.value"] = step.query;
  step.documents.forEach((doc, i) => {
    const prefix = `retrieval.documents.${i}.document`;
    attributes[`${prefix}.id`] = doc.id;
    attributes[`${prefix}.content`] = doc.text;
    if ("score" in doc) attributes[`${prefix}.score`] = doc.score;
  });
  return attributes;
}

function llmAttributes(step) {
  const attributes = {
    [OI_KIND]: "LLM",
    "llm.output_messages.0.message.role": "assistant",
    "llm.output_messages.0.message.content": step.output,
  };
  if ("model" in step) attributes["llm.model_name"] = step.model;
  if ("prompt" in step) attributes["input.value"] = step.prompt;
  return attributes;
}

/** A value of a scenario as the SDK takes it: bytes and artifacts are wrapped in the file. */
function decode(raw) {
  if (typeof raw === "object" && "bytes_hex" in raw) {
    return new Uint8Array(Buffer.from(raw.bytes_hex, "hex"));
  }
  if (typeof raw === "object" && "artifact" in raw) {
    const { kind, id, hash } = raw.artifact;
    return artifact(kind, id, { hash });
  }
  return raw;
}

/** The error a `pipeline` step throws inside the block, for the driver to swallow. */
class ScenarioError extends Error {}

/** The children, then the outputs, then the error of a `pipeline`. */
async function playPipeline(tracer, running, spec) {
  if (spec.async) await sleep(CLOCK_STEP_MS);
  await runSteps(tracer, spec.steps ?? []);
  for (const output of spec.outputs ?? []) {
    running.output(decode(output.value), { derivedFrom: output.derived_from?.map(decode) });
  }
  if (spec.error !== undefined) throw new ScenarioError(spec.error);
}

async function runPipeline(tracer, spec) {
  const options = {
    name: spec.name,
    parent: spec.parent,
    step: spec.step,
    inputs: (spec.inputs ?? []).map(decode),
    attempt: spec.attempt,
    propagate: spec.propagate,
  };
  await sleep(CLOCK_STEP_MS);
  try {
    if (spec.op === "step") {
      await step(
        spec.name,
        { inputs: options.inputs, attempt: spec.attempt, propagate: spec.propagate },
        (running) => playPipeline(tracer, running, spec),
      );
    } else {
      await pipeline(spec.id, options, (running) => playPipeline(tracer, running, spec));
    }
  } catch (error) {
    if (!(error instanceof ScenarioError)) throw error; // the step ended with the error; the scenario goes on
  }
}

/** A `current_trace_id` step: check there is one or none, and keep it. */
function readTraceId(spec) {
  const found = currentTraceId();
  if ((found === undefined || found === null) !== (spec.expect === "none")) {
    throw new Error(`currentTraceId() is ${found}, expected ${spec.expect}`);
  }
  if (spec.expect === "some") previousTrace = found;
}

let logging = false;

/** Start reporting the diag log (once) and say which score comes next. */
function markScore(name) {
  if (!logging) {
    const warning = (...args) =>
      process.stderr.write(`@warning ${JSON.stringify(args.map(String).join(" "))}\n`);
    const quiet = () => {};
    diag.setLogger(
      { error: warning, warn: warning, info: quiet, debug: quiet, verbose: quiet },
      { logLevel: DiagLogLevel.WARN, suppressOverrideMessage: true },
    );
    logging = true;
  }
  process.stderr.write(`@score ${name}\n`);
}

/** A `score` step: `score()` with the options of the step only. */
async function sendScore(spec) {
  const traceId = spec.trace === "previous" ? previousTrace : currentTraceId();
  const options = {};
  if (spec.current_span) options.spanId = trace.getActiveSpan().spanContext().spanId;
  if ("item_ref" in spec) options.itemRef = spec.item_ref;
  for (const key of ["comment", "source", "author"]) {
    if (key in spec) options[key] = spec[key];
  }
  markScore(spec.name);
  await score(traceId, spec.name, spec.value, options);
}

/** A `refused` step: the child steps while the stub refuses connections. */
async function runRefused(tracer, spec) {
  const url = `${process.env.OTEL_EXPORTER_OTLP_ENDPOINT}/_stub/refuse`;
  const answer = await globalThis.fetch(url, {
    method: "POST",
    body: JSON.stringify({ ms: REFUSED_MS }),
  });
  await answer.arrayBuffer();
  await runSteps(tracer, spec.steps);
  await sleep(REFUSED_WAIT_MS);
}

/** A `selection` step: the wrapped function, or with `block` `selectionSpan`. */
async function runSelection(spec) {
  // With `pair` the step receives the two entry list of the item and that number.
  const items = spec.items.map(({ pair, ...item }) => (pair === undefined ? item : [item, pair]));
  const kept = spec.keep.map((k) => (typeof k === "number" ? items[k] : k));
  const options = { reason: spec.reason, source: spec.source };
  const fail = () => {
    if (spec.error !== undefined) throw new ScenarioError(spec.error);
  };
  try {
    if (spec.block) {
      await selectionSpan(spec.name, { items, ...options }, async (running) => {
        running.keep(kept);
        fail();
      });
    } else {
      // The step receives the items as its first argument, which it does not read here.
      const select = selection(spec.name, options, () => {
        fail();
        return kept;
      });
      await select.call(undefined, items);
    }
  } catch (error) {
    if (!(error instanceof ScenarioError)) throw error; // the step ended with the error; the scenario goes on
  }
}

async function runSteps(tracer, steps) {
  for (const step of steps) await runStep(tracer, step);
}

async function runStep(tracer, step) {
  if (step.op === "conversation") {
    const options = {
      endUserId: step.end_user_id,
      title: step.title,
      propagate: step.propagate,
    };
    await sleep(CLOCK_STEP_MS);
    try {
      // With `turn` the block gets the turn, as `agentTurn` hands it.
      await conversation(step.id, { ...options, turn: step.turn }, async (turn) => {
        if (step.input !== undefined) turn.setInput(step.input);
        await runSteps(tracer, step.steps);
        if (step.output !== undefined) turn.setOutput(step.output);
        if (step.error !== undefined) throw new ScenarioError(step.error);
      });
    } catch (error) {
      if (!(error instanceof ScenarioError)) throw error; // the block ended with the error; the scenario goes on
    }
    return;
  }
  if (step.op === "pipeline" || step.op === "step") {
    await runPipeline(tracer, step);
    return;
  }
  if (step.op === "agent_turn") {
    await sleep(CLOCK_STEP_MS);
    try {
      await agentTurn(step.agent, async (turn) => {
        if (step.input !== undefined) turn.setInput(step.input);
        await runSteps(tracer, step.steps);
        if (step.output !== undefined) turn.setOutput(step.output);
        if (step.error !== undefined) throw new ScenarioError(step.error);
      });
    } catch (error) {
      if (!(error instanceof ScenarioError)) throw error; // the turn ended with the error; the scenario goes on
    }
    return;
  }
  if (step.op === "tool") {
    await sleep(CLOCK_STEP_MS);
    try {
      await tool(step.name, { callId: step.call_id }, async () => {
        await runSteps(tracer, step.steps ?? []);
        if (step.error !== undefined) throw new ScenarioError(step.error);
      });
    } catch (error) {
      if (!(error instanceof ScenarioError)) throw error; // the tool ended with the error; the scenario goes on
    }
    return;
  }
  if (step.op === "data_write") {
    await sleep(CLOCK_STEP_MS);
    await dataWriteSpan(step.source, step.ids, undefined, async () => {
      await runSteps(tracer, step.steps ?? []);
    });
    return;
  }
  if (step.op === "current_trace_id") {
    readTraceId(step);
    return;
  }
  if (step.op === "score") {
    await sendScore(step);
    return;
  }
  if (step.op === "record_evaluation") {
    recordEvaluation(step.name, step.value, step.explanation);
    return;
  }
  if (step.op === "refused") {
    await runRefused(tracer, step);
    return;
  }
  if (step.op === "selection") {
    await sleep(CLOCK_STEP_MS);
    await runSelection(step);
    return;
  }
  let attributes;
  if (step.op === "span") attributes = step.attributes ?? {};
  else if (step.op === "retrieval") attributes = retrievalAttributes(step);
  else if (step.op === "llm") attributes = llmAttributes(step);
  else throw new Error(`unknown step ${step.op}`);
  const defaultName = { retrieval: "retrieve", llm: "generate" }[step.op] ?? "";
  await sleep(CLOCK_STEP_MS);
  await tracer.startActiveSpan(step.name ?? defaultName, { attributes }, async (span) => {
    try {
      await runSteps(tracer, step.steps ?? []);
    } finally {
      span.end();
    }
  });
}

const scenario = JSON.parse(readFileSync(process.argv[2], "utf8"));
const sdk = init();
await runSteps(trace.getTracer("ctxflow-conformance"), scenario.steps);
await sdk.shutdown();
