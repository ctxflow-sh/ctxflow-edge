// JavaScript conformance driver: plays one scenario with `init()` and the OTel API.
//
// Usage: `node run.mjs <scenario.json>`. The harness sets the environment (the scenario `env` and
// `OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
// section 7. Needs `npm ci` and `npm run build --workspaces` (the SDK is imported from its dist).
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { trace } from "@opentelemetry/api";
import { conversation, init } from "@ctxflow/otel";

const OI_KIND = "openinference.span.kind";
// Spans start at least 2 ms apart, so the order of their start times survives a 1 ms clock.
const CLOCK_STEP_MS = 2;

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

async function runSteps(tracer, steps) {
  for (const step of steps) await runStep(tracer, step);
}

async function runStep(tracer, step) {
  if (step.op === "conversation") {
    const options = {
      userId: step.user_id,
      sessionId: step.session_id,
      turn: step.turn,
      title: step.title,
    };
    await conversation(step.id, options, () => runSteps(tracer, step.steps));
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
