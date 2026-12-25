// JavaScript driver of the `prompt()` conformance: `node prompt_run.mjs <script.json>`.
//
// The format of the script and of the output is in `conformance/prompt_harness.py`. Needs `npm ci`
// and `npm run build --workspaces` (the SDK is imported from its dist).
import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { setTimeout as sleep } from "node:timers/promises";
import { format } from "node:util";
import { context, diag, DiagLogLevel, propagation, trace } from "@opentelemetry/api";

// The `advance` step: the clock is shifted before the SDK is imported. `realNow` is not moved.
const realNow = performance.now.bind(performance);
let offsetMs = 0;
performance.now = () => realNow() + offsetMs;

const { conversation, init, prompt } = await import("@ctxflow/otel");

const WAIT_MS = 5000;
const SETTLE_MS = 300;

/** The error of the `raise` step. */
class ApplicationError extends Error {}

const log = [];
const warnings = [];

/** Every diagnostic record as text, and the warnings of the SDK apart. */
function record(level) {
  return (...args) => {
    const line = `${level} ${format(...args)}`;
    log.push(line);
    if (level === "warn" && line.includes("ctxflow")) warnings.push(line);
  };
}

const tracer = () => trace.getTracer("ctxflow-conformance");
const results = [];
// Contexts kept by `capture`.
const captured = new Map();
// Work started by `defer`, and what lets it go on.
const deferred = [];
let resume = () => undefined;
let resumed = new Promise((resolve) => (resume = resolve));

/** `kind` is `unavailable` for a plain `Error` of the download, `value` for one of `render`. */
function failure(error, plainKind) {
  const name = error?.constructor?.name ?? typeof error;
  const kind = error instanceof TypeError ? "type" : name === "Error" ? plainKind : name;
  return { error: kind, message: String(error?.message ?? error) };
}

/** A `prompt` step: its result takes its place before the results of its children. */
async function runPrompt(control, step, body = () => runSteps(control, step.steps ?? [])) {
  const result = {};
  results.push(result);
  const args =
    step.args ??
    Object.fromEntries(
      ["name", "key", "fallback"].filter((k) => k in step).map((k) => [k, step[k]]),
    );
  const { name, ...options } = args;
  const started = realNow();
  let entered = false;
  const block = async (value) => {
    entered = true;
    result.ms = realNow() - started;
    Object.assign(result, { name: value.name, version: value.version, text: value.text });
    if ("render" in step) {
      try {
        result.rendered = value.render(step.render);
      } catch (error) {
        Object.assign(result, failure(error, "value"));
      }
    }
    await body();
  };
  try {
    if (Object.keys(options).length === 0) await prompt(name, block);
    else await prompt(name, options, block);
  } catch (error) {
    // Reported, and judged by the harness.
    if (error instanceof ApplicationError) result.raised = true;
    else {
      result.ms ??= realNow() - started;
      Object.assign(result, failure(error, entered ? "block" : "unavailable"));
    }
  }
}

/** Two sibling blocks open at the same time; the first one runs its steps and ends first. */
async function runOverlap(control, [first, second]) {
  let secondOpen;
  let firstEnded;
  const opened = new Promise((resolve) => (secondOpen = resolve));
  const ended = new Promise((resolve) => (firstEnded = resolve));
  const one = runPrompt(control, first, async () => {
    await opened;
    await runSteps(control, first.steps ?? []);
  }).finally(firstEnded);
  const two = runPrompt(control, second, async () => {
    secondOpen();
    await ended;
    await runSteps(control, second.steps ?? []);
  }).finally(secondOpen);
  await Promise.all([one, two]);
}

async function count(control) {
  const answer = await globalThis.fetch(`${control}/_control/requests`);
  return Number(await answer.text());
}

/** Wait until the server has `expected` requests, then a little more: a stray one shows. */
async function requests(control, expected) {
  const deadline = realNow() + WAIT_MS;
  while ((await count(control)) < expected && realNow() < deadline) await sleep(20);
  await sleep(SETTLE_MS);
  return { count: await count(control) };
}

async function until(step) {
  const deadline = realNow() + WAIT_MS;
  for (;;) {
    const version = await prompt(step.name, (value) => value.version);
    if (version === step.expect.version || realNow() > deadline) return { version };
    await sleep(50);
  }
}

async function runSteps(control, steps) {
  for (const step of steps) await runStep(control, step);
}

async function runStep(control, step) {
  const children = () => runSteps(control, step.steps ?? []);
  switch (step.op) {
    case "prompt":
      await runPrompt(control, step);
      break;
    case "capture":
      captured.set(step.id, context.active());
      break;
    case "attach":
      await context.with(captured.get(step.id), children);
      break;
    case "overlap":
      await runOverlap(control, step.blocks);
      break;
    case "defer":
      // The chain is made here, so it has the context of this point.
      deferred.push(resumed.then(children));
      break;
    case "resume":
      resume();
      await Promise.all(deferred.splice(0));
      resumed = new Promise((resolve) => (resume = resolve));
      break;
    case "advance":
      offsetMs += step.seconds * 1000;
      break;
    case "requests":
      results.push(await requests(control, step.expect));
      break;
    case "until":
      results.push(await until(step));
      break;
    case "span":
      await tracer().startActiveSpan(step.name, async (span) => {
        try {
          await children();
        } finally {
          span.end();
        }
      });
      break;
    case "conversation":
      await conversation(step.id, {}, children);
      break;
    case "baggage": {
      const entries = Object.entries(step.entries).map(([key, value]) => [key, { value }]);
      const incoming = propagation.createBaggage(Object.fromEntries(entries));
      await context.with(propagation.setBaggage(context.active(), incoming), children);
      break;
    }
    case "headers": {
      const headers = {};
      propagation.inject(context.active(), headers);
      const entries = propagation.getActiveBaggage()?.getAllEntries() ?? [];
      const baggage = Object.fromEntries(entries.map(([key, entry]) => [key, entry.value]));
      results.push({ headers, baggage });
      break;
    }
    case "raise":
      throw new ApplicationError("the application failed");
    default:
      throw new Error(`unknown step ${step.op}`);
  }
}

const script = JSON.parse(readFileSync(process.argv[2], "utf8"));
const levels = ["error", "warn", "info", "debug", "verbose"];
diag.setLogger(Object.fromEntries(levels.map((level) => [level, record(level)])), DiagLogLevel.ALL);
const sdk = init();
await runSteps(script.control, script.steps);
await sdk.shutdown();
console.log(JSON.stringify({ results, warnings, log: log.join("\n") }));
