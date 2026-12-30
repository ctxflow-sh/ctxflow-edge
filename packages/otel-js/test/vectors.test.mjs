// Tier 1: the language-neutral vectors of `config.json`, `identity.json`, `data-read.json`, `data-write.json`, `data-operation.json`, `plain-value.json`, `step.json`, `text-hash.json`, `source-hash.json`, `as-id.json`, `chunk-text-hashes.json`, `chunk-id.json` and `source-modified-at.json` (docs/sdk-spec.md, section 6).
// Runs against the built package: `npm run build --workspaces && npm test -w @ctxflow/otel`.
import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  context,
  diag,
  DiagLogLevel,
  propagation,
  ROOT_CONTEXT,
  SpanStatusCode,
  trace,
} from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
  TracerProvider,
} from "@opentelemetry/sdk-trace";
import { _resetOnceWarnings } from "../dist/active-span.js";
import {
  Config,
  ConfigError,
  IdentityProcessor,
  OTEL_ENV_DEFAULTS,
  VERSION,
  artifact,
  asId,
  chunkId,
  chunkTextHashes,
  contentHash,
  agentTurn,
  conversation,
  conversationContext,
  dataOperation,
  dataRead,
  dataWrite,
  dataWriteSpan,
  declareDataOperation,
  declareDataRead,
  normalizeText,
  pipeline,
  pipelineContext,
  step,
  plainValueId,
  sourceHash,
  sourceModifiedAtAttributes,
  stepAttributes,
  textHash,
} from "@ctxflow/otel";

/** Parse JSON keeping every integer beyond 2**53 as a `BigInt` (no loss). */
function readVectors(name) {
  const url = new URL(
    `../../semconv/src/ctxflow_semconv/conformance/${name}.json`,
    import.meta.url,
  );
  return JSON.parse(readFileSync(url, "utf8"), (_key, value, { source }) =>
    typeof value === "number" && /^-?\d+$/.test(source) && !Number.isSafeInteger(value)
      ? BigInt(source)
      : value,
  );
}

context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());

test("conversation and pipeline warn once when the block marks no span", () => {
  _resetOnceWarnings();
  const messages = [];
  diag.setLogger(
    { warn: (m) => messages.push(m), error() {}, info() {}, debug() {}, verbose() {} },
    DiagLogLevel.WARN,
  );
  try {
    // A span starts inside the block: no warning.
    conversation("c-1", () => agentTurn("a", () => undefined));
    // A span is active at the call: no warning.
    trace.getTracer("t").startActiveSpan("request", (span) => {
      conversation("c-2", () => pipeline("p-1", () => undefined));
      span.end();
    });
    // A reopen with the same id shares the mark of the outer block.
    conversation("c-5", () => conversation("c-5", () => agentTurn("a", () => undefined)));
    pipeline("p-5", () => pipeline("p-5", () => agentTurn("a", () => undefined)));
    // A span is active but sampled out: it is still a span.
    new TracerProvider({
      sampler: { shouldSample: () => ({ decision: 0 }), toString: () => "off" },
    })
      .getTracer("t")
      .startActiveSpan("request", (span) => {
        conversation("c-6", () => pipeline("p-6", () => undefined));
        span.end();
      });
    assert.deepEqual(messages, []);
    conversation("c-3", () => undefined);
    conversation("c-4", () => undefined);
    assert.equal(messages.length, 1);
    assert.match(messages[0], /conversation marked no span/);
    pipeline("p-2", () => undefined);
    assert.equal(messages.length, 2);
    assert.match(messages[1], /pipeline marked no span/);
  } finally {
    diag.disable();
  }
});

test("step warns once outside a pipeline and not inside one", () => {
  _resetOnceWarnings();
  const messages = [];
  diag.setLogger(
    { warn: (m) => messages.push(m), error() {}, info() {}, debug() {}, verbose() {} },
    DiagLogLevel.WARN,
  );
  try {
    pipeline("run-1", () => step("inside", () => undefined));
    assert.deepEqual(messages, [], "inside a pipeline");
    step("outside", () => undefined);
    step("outside", () => undefined);
    assert.equal(messages.length, 1, "outside a pipeline, twice");
    assert.match(messages[0], /belongs to no run/, "the text of the warning");
  } finally {
    diag.disable();
  }
});

test("config: otel_env_defaults", () => {
  assert.deepEqual(OTEL_ENV_DEFAULTS, readVectors("config").otel_env_defaults);
});

test("the embedded VERSION is the package version", () => {
  const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
  assert.equal(VERSION, manifest.version);
});

for (const vector of readVectors("config").cases) {
  test(`config: ${vector.name}`, () => {
    if (vector.expected.error !== undefined) {
      assert.throws(
        () => Config.fromEnv(vector.env),
        (error) => error instanceof ConfigError && error.variable === vector.expected.error,
      );
      return;
    }
    const expected = vector.expected.config;
    const config = Config.fromEnv(vector.env);
    assert.equal(config.deterministicIds, expected.deterministic_ids);
  });
}

/** Start one span under a context whose baggage is `entries`; return its attributes and the warned keys. */
function spanAttributes(entries) {
  const warnings = [];
  const exporter = new InMemorySpanExporter();
  const provider = new TracerProvider({
    spanProcessors: [
      new IdentityProcessor((message) => warnings.push(message)),
      new SimpleSpanProcessor({ exporter }),
    ],
  });
  const baggage = propagation.createBaggage(
    Object.fromEntries(Object.entries(entries).map(([k, value]) => [k, { value }])),
  );
  const ctx = propagation.setBaggage(ROOT_CONTEXT, baggage);
  provider.getTracer("t").startSpan("s", {}, ctx).end();
  const [span] = exporter.getFinishedSpans();
  return { attributes: { ...span.attributes }, warnings };
}

for (const vector of readVectors("identity").cases) {
  test(`identity: ${vector.name}`, () => {
    const { attributes, warnings } = spanAttributes(vector.baggage);
    const { expected } = vector;
    assert.deepEqual(attributes, expected.attributes);
    assert.equal(warnings.length, expected.warnings.length);
    expected.warnings.forEach((key, i) => assert.ok(warnings[i].includes(key)));
  });
}

for (const vector of readVectors("identity").conversation) {
  test(`conversation: ${vector.name}`, () => {
    const { conversation_id: id, end_user_id: endUserId, title, propagate } = vector.args;
    const build = () => conversationContext(id, { endUserId, title, propagate }, ROOT_CONTEXT);
    if (vector.expected.error !== undefined) {
      assert.throws(
        build,
        (error) => error instanceof TypeError && error.message.includes(vector.expected.error),
      );
      return;
    }
    const entries = Object.fromEntries(
      propagation
        .getBaggage(build())
        .getAllEntries()
        .map(([key, entry]) => [key, entry.value]),
    );
    assert.deepEqual(entries, vector.expected.baggage);
  });
}

for (const vector of readVectors("identity").pipeline) {
  test(`pipeline: ${vector.name}`, () => {
    const { pipeline_id: id, name, parent, propagate } = vector.args;
    const base = propagation.setBaggage(
      ROOT_CONTEXT,
      propagation.createBaggage(
        Object.fromEntries(Object.entries(vector.baggage).map(([k, value]) => [k, { value }])),
      ),
    );
    const build = () => pipelineContext(id, { name, parent, propagate }, base);
    if (vector.expected.error !== undefined) {
      assert.throws(
        build,
        (error) => error instanceof TypeError && argumentOf(error) === vector.expected.error,
      );
      return;
    }
    const entries = Object.fromEntries(
      propagation
        .getBaggage(build())
        .getAllEntries()
        .map(([key, entry]) => [key, entry.value]),
    );
    assert.deepEqual(entries, vector.expected.baggage);
  });
}

/** The name of the invalid argument: the message of the SDK starts with it. */
function argumentOf(error) {
  return error.message.split(" ")[0].replace(/:$/, "");
}

/** A value of a vector as the SDK takes it: bytes and artifacts are wrapped in the file. */
function decode(raw) {
  if (raw !== null && typeof raw === "object" && "bytes_hex" in raw) {
    return new Uint8Array(Buffer.from(raw.bytes_hex, "hex"));
  }
  if (raw !== null && typeof raw === "object" && "artifact" in raw) {
    const { kind, id, hash } = raw.artifact;
    return artifact(kind, id, { hash });
  }
  return raw;
}

const plainVectors = readVectors("plain-value");
for (const vector of plainVectors.cases) {
  test(`plain_value_id: ${vector.name}`, () => {
    if (vector.expected.error !== undefined) {
      assert.throws(
        () => plainValueId(decode(vector.value)),
        (error) => error instanceof Error && argumentOf(error) === vector.expected.error,
      );
      return;
    }
    assert.deepEqual(plainValueId(decode(vector.value)), [
      vector.expected.id,
      vector.expected.basis,
    ]);
  });
}

for (const vector of plainVectors.artifact) {
  test(`artifact: ${vector.name}`, () => {
    const { kind, id, hash } = vector.args;
    if (vector.expected.error !== undefined) {
      assert.throws(
        () => artifact(kind, id, { hash }),
        (error) => error instanceof Error && argumentOf(error) === vector.expected.error,
      );
      return;
    }
    const made = artifact(kind, id, { hash });
    assert.deepEqual({ kind: made.kind, id: made.id, hash: made.hash ?? null }, vector.expected);
  });
}

/** The `step_attributes` vector arguments as the SDK takes them. */
function stepArguments(args) {
  const inputs = Array.isArray(args.inputs) ? args.inputs.map(decode) : (args.inputs ?? []);
  const outputs = (args.outputs ?? []).map((o) => ({
    value: decode(o.value),
    derivedFrom: o.derived_from === undefined ? undefined : o.derived_from.map(decode),
  }));
  return [args.name, inputs, outputs, { attempt: args.attempt, maxItems: args.max_items }];
}

for (const vector of readVectors("step").cases) {
  test(`step: ${vector.name}`, () => {
    const { args, expected } = vector;
    if (expected.error !== undefined) {
      assert.throws(
        () => stepAttributes(...stepArguments(args)),
        (error) => error instanceof Error && argumentOf(error) === expected.error,
      );
      return;
    }
    assert.deepEqual(stepAttributes(...stepArguments(args)), expected.attributes);
    if (args.max_items !== undefined) return; // `pipeline(step=...)` always uses the default limit
    // `pipeline(step=...)` starts a `step <name>` span with the same attributes and the pipeline id.
    const [name, inputs, outputs] = stepArguments(args);
    writeExporter.reset();
    pipeline("run-1", { step: name, inputs, attempt: args.attempt }, (running) => {
      for (const { value, derivedFrom } of outputs) running.output(value, { derivedFrom });
    });
    const [span] = writeExporter.getFinishedSpans();
    assert.equal(span.name, `step ${name}`);
    assert.deepEqual(
      { ...span.attributes },
      { "ctxflow.pipeline.id": "run-1", ...expected.attributes },
    );
  });
}

/** The `data_read` vector arguments as the SDK takes them. */
function dataReadArgs(args) {
  return [
    args.kind,
    args.source,
    args.ids,
    args.versions,
    { status: args.status, rowCount: args.row_count, truncated: args.truncated, title: args.title },
  ];
}

for (const vector of readVectors("data-read").cases) {
  test(`data_read: ${vector.name}`, async () => {
    assert.deepEqual(dataRead(...dataReadArgs(vector.args)), vector.expected);
    // The wrapper writes the same attributes on the active span.
    const exporter = new InMemorySpanExporter();
    const provider = new TracerProvider({
      spanProcessors: [new SimpleSpanProcessor({ exporter })],
    });
    provider.getTracer("t").startActiveSpan("tool", (span) => {
      declareDataRead(...dataReadArgs(vector.args));
      span.end();
    });
    await provider.forceFlush();
    const [span] = exporter.getFinishedSpans();
    assert.deepEqual({ ...span.attributes }, vector.expected);
  });
}

// Relies on being the first call that triggers this helper's warning (module-level Set, no reset).
test("declareDataRead warns once when the active span has ended", () => {
  const messages = [];
  diag.setLogger(
    { warn: (m) => messages.push(m), error() {}, info() {}, debug() {}, verbose() {} },
    DiagLogLevel.WARN,
  );
  try {
    const provider = new TracerProvider({ spanProcessors: [] });
    provider.getTracer("t").startActiveSpan("tool", (span) => {
      span.end();
      declareDataRead("sql", "client.customers", ["1"]);
      declareDataRead("sql", "client.customers", ["2"]);
    });
  } finally {
    diag.disable();
  }
  assert.equal(messages.length, 1);
  assert.match(
    messages[0],
    /declareDataRead wrote nothing because the active span is not recording \(it ended or was sampled out\)/,
  );
});

const writeExporter = new InMemorySpanExporter();
const globalProvider = new TracerProvider({
  spanProcessors: [new IdentityProcessor(), new SimpleSpanProcessor({ exporter: writeExporter })],
});
trace.setGlobalTracerProvider(globalProvider);

for (const vector of readVectors("data-write").cases) {
  test(`data_write: ${vector.name}`, () => {
    const { source, ids, versions } = vector.args;
    assert.deepEqual(dataWrite(source, ids, versions), vector.expected);
    // The span helper starts a `data.write` span with the same attributes.
    writeExporter.reset();
    dataWriteSpan(source, ids, versions, () => undefined);
    const [span] = writeExporter.getFinishedSpans();
    assert.equal(span.name, "data.write");
    assert.deepEqual({ ...span.attributes }, vector.expected);
  });
}

test("dataWriteSpan: an async block ends the span after its await", async () => {
  writeExporter.reset();
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const done = dataWriteSpan("client.orders", ["1"], ["2"], async () => {
    await gate;
    return "written";
  });
  assert.equal(writeExporter.getFinishedSpans().length, 0, "the span ended before the await");
  release();
  assert.equal(await done, "written");
  const [span] = writeExporter.getFinishedSpans();
  assert.equal(span.name, "data.write");
  assert.equal(span.status.code, SpanStatusCode.UNSET);
});

test("dataWriteSpan: a rejected async block marks the span as an error and rejects", async () => {
  writeExporter.reset();
  await assert.rejects(
    dataWriteSpan("client.orders", ["1"], ["2"], async () => {
      await Promise.resolve();
      throw new Error("write failed");
    }),
    /write failed/,
  );
  const [span] = writeExporter.getFinishedSpans();
  assert.equal(span.status.code, SpanStatusCode.ERROR);
  assert.equal(span.status.message, "write failed");
});

/** A thenable that throws when its `then` is read, or when it is called. */
const throwingThenables = {
  "a getter that throws": {
    get then() {
      throw new Error("then getter failed");
    },
  },
  "a then that throws": {
    then() {
      throw new Error("then failed");
    },
  },
};

for (const [label, thenable] of Object.entries(throwingThenables)) {
  test(`pipeline step: a block that returns a thenable with ${label} ends the span once as an error`, () => {
    writeExporter.reset();
    let running;
    assert.throws(
      () =>
        pipeline("run-1", { step: "ocr" }, (current) => {
          running = current;
          return thenable;
        }),
      /then (getter )?failed/,
    );
    const spans = writeExporter.getFinishedSpans();
    assert.equal(spans.length, 1);
    assert.equal(spans[0].status.code, SpanStatusCode.ERROR);
    assert.equal(spans[0].ended, true);
    assert.equal(running.span?.isRecording(), false);
    assert.throws(() => running.output("late"));
  });

  test(`dataWriteSpan: a block that returns a thenable with ${label} ends the span once as an error`, () => {
    writeExporter.reset();
    assert.throws(
      () => dataWriteSpan("client.orders", ["1"], ["2"], () => thenable),
      /then (getter )?failed/,
    );
    const spans = writeExporter.getFinishedSpans();
    assert.equal(spans.length, 1);
    assert.equal(spans[0].status.code, SpanStatusCode.ERROR);
  });
}

for (const vector of readVectors("data-operation").cases) {
  test(`data_operation: ${vector.name}`, async () => {
    const { operation } = vector.args;
    assert.deepEqual(dataOperation(operation), vector.expected);
    // The wrapper writes the same attributes on the active span.
    const exporter = new InMemorySpanExporter();
    const provider = new TracerProvider({
      spanProcessors: [new SimpleSpanProcessor({ exporter })],
    });
    provider.getTracer("t").startActiveSpan("call", (span) => {
      declareDataOperation(operation);
      span.end();
    });
    await provider.forceFlush();
    const [span] = exporter.getFinishedSpans();
    assert.deepEqual({ ...span.attributes }, vector.expected);
  });
}

const textVectors = readVectors("text-hash").cases;
test("text-hash: normalizeText, textHash and contentHash", () => {
  for (const { text, normalized, hash } of textVectors) {
    assert.equal(normalizeText(text), normalized, JSON.stringify(text));
    assert.equal(textHash(text), hash, JSON.stringify(text));
    assert.equal(contentHash(text), hash, JSON.stringify(text));
  }
});

test("source-hash: bytes, and the string as UTF-8", () => {
  for (const { data_hex: hex, hash, text } of readVectors("source-hash").cases) {
    assert.equal(sourceHash(Buffer.from(hex, "hex")), hash, hex);
    assert.equal(sourceHash(new Uint8Array(Buffer.from(hex, "hex"))), hash, hex);
    if (text !== undefined) assert.equal(sourceHash(text), hash, hex);
  }
});

test("as-id: the id as the store holds it", () => {
  for (const { value, id } of readVectors("as-id").cases) {
    assert.equal(asId(value), id, String(value));
  }
});

test("chunk-id: the deterministic id of the coordinates of a chunk", () => {
  for (const c of readVectors("chunk-id").cases) {
    assert.equal(
      chunkId(c.source_id, c.source_version, c.chunker_version, c.ordinal),
      c.id,
      `${c.source_id}|${c.source_version}|${c.ordinal}`,
    );
  }
});

test("chunk-id: a number past the safe integers is rejected, its digits as a string or bigint are not", () => {
  const { js_rejected_ordinals: rejected } = readVectors("chunk-id");
  assert.ok(rejected.length > 0);
  // readVectors makes an integer past 2**53 a BigInt: the vector means the JavaScript number.
  for (const ordinal of [...rejected.map(Number), Number.NaN, Number.POSITIVE_INFINITY]) {
    assert.throws(
      () => chunkId("doc.txt", "v1", "fixed-size-512", ordinal),
      TypeError,
      String(ordinal),
    );
  }
  const big = readVectors("chunk-id").cases.find((c) => c.ordinal === "1000000000000000000000");
  assert.equal(chunkId("doc.txt", "v1", "fixed-size-512", 10n ** 21n), big.id);
});

test("chunk-text-hashes: one hash per text, empty where there is none", () => {
  for (const { texts, hashes } of readVectors("chunk-text-hashes").cases) {
    assert.deepEqual(chunkTextHashes(texts), hashes, JSON.stringify(texts));
  }
});

// `conversation()` and `pipeline()` mark the spans of their block; a turn and a step each open a span.
const marksExporter = writeExporter;
const markTracer = globalProvider.getTracer("app");

/** The attribute `key` of a span, or `undefined`. */
const attr = (span, key) => span.attributes[key];

test("conversation: opens no span; two turns are two traces with the same conversation id", () => {
  marksExporter.reset();
  conversation("conv-1", { endUserId: "u1", title: "Hello" }, () => {
    agentTurn("bot", () => {});
    agentTurn("bot", () => {});
  });
  const [first, second] = marksExporter.getFinishedSpans();
  assert.equal(marksExporter.getFinishedSpans().length, 2);
  assert.equal(first.name, "invoke_agent bot");
  assert.equal(first.parentSpanContext, undefined);
  assert.equal(second.parentSpanContext, undefined);
  assert.notEqual(first.spanContext().traceId, second.spanContext().traceId);
  for (const span of [first, second]) {
    assert.equal(attr(span, "ctxflow.conversation.id"), "conv-1");
    assert.equal(attr(span, "ctxflow.end_user.id"), "u1");
    assert.equal(attr(span, "ctxflow.conversation.title"), "Hello");
  }
});

test("conversation: a turn inside an outer active span is its child", () => {
  marksExporter.reset();
  conversation("conv-1", () => {
    markTracer.startActiveSpan("request", (request) => {
      agentTurn("bot", () => {});
      request.end();
    });
  });
  const [turn, request] = marksExporter.getFinishedSpans();
  assert.equal(request.name, "request");
  assert.equal(turn.parentSpanContext?.spanId, request.spanContext().spanId);
  assert.equal(turn.spanContext().traceId, request.spanContext().traceId);
  assert.equal(attr(turn, "ctxflow.conversation.id"), "conv-1");
});

for (const propagate of [true, false]) {
  test(`conversation: marks reach the spans, the baggage only with propagate=${String(propagate)}`, async () => {
    marksExporter.reset();
    let seen;
    await conversation("conv-1", { endUserId: "u1", title: "Hello", propagate }, async () => {
      await Promise.resolve();
      seen = Object.fromEntries(
        (propagation.getActiveBaggage()?.getAllEntries() ?? []).map(([k, e]) => [k, e.value]),
      );
      agentTurn("bot", () => {});
    });
    const [turn] = marksExporter.getFinishedSpans();
    assert.equal(attr(turn, "ctxflow.conversation.id"), "conv-1");
    assert.equal(attr(turn, "ctxflow.end_user.id"), "u1");
    assert.equal(attr(turn, "ctxflow.conversation.title"), "Hello");
    // The title is never in the baggage.
    assert.deepEqual(
      seen,
      propagate ? { "ctxflow.conversation.id": "conv-1", "ctxflow.end_user.id": "u1" } : {},
    );
  });
}

test("conversation: a default block does not inherit the outer one", () => {
  marksExporter.reset();
  conversation("outer", { endUserId: "u-outer", title: "Outer", propagate: true }, () => {
    conversation("inner", () => {
      assert.equal(propagation.getActiveBaggage()?.getAllEntries().length ?? 0, 0);
      agentTurn("bot", () => {});
    });
    agentTurn("bot", () => {});
  });
  const [inner, outer] = marksExporter.getFinishedSpans();
  assert.equal(attr(inner, "ctxflow.conversation.id"), "inner");
  assert.equal(attr(inner, "ctxflow.end_user.id"), undefined);
  assert.equal(attr(inner, "ctxflow.conversation.title"), undefined);
  assert.equal(attr(outer, "ctxflow.conversation.id"), "outer");
  assert.equal(attr(outer, "ctxflow.end_user.id"), "u-outer");
});

test("conversation: an error in the block propagates unchanged", () => {
  marksExporter.reset();
  assert.throws(
    () =>
      conversation("conv-1", () => {
        throw new Error("boom");
      }),
    /boom/,
  );
  assert.equal(marksExporter.getFinishedSpans().length, 0);
});

for (const propagate of [true, false]) {
  test(`pipeline: steps are separate traces that share the pipeline id (propagate=${String(propagate)})`, () => {
    marksExporter.reset();
    pipeline("run-1", { name: "crm-sync", propagate }, (block) => {
      assert.equal(block.span, undefined);
      assert.throws(() => block.output("x"), /no step/);
      pipeline("run-1", { step: "a" }, () => {
        pipeline("run-1", { step: "b" }, () => {});
      });
      pipeline("run-1", { step: "c" }, () => {});
    });
    const spans = Object.fromEntries(marksExporter.getFinishedSpans().map((s) => [s.name, s]));
    assert.deepEqual(Object.keys(spans).sort(), ["step a", "step b", "step c"]);
    assert.equal(spans["step a"].parentSpanContext, undefined);
    assert.equal(spans["step c"].parentSpanContext, undefined);
    assert.equal(spans["step b"].parentSpanContext?.spanId, spans["step a"].spanContext().spanId);
    assert.notEqual(spans["step a"].spanContext().traceId, spans["step c"].spanContext().traceId);
    for (const span of Object.values(spans)) {
      assert.equal(attr(span, "ctxflow.pipeline.id"), "run-1");
      assert.equal(attr(span, "ctxflow.pipeline.name"), "crm-sync");
    }
  });
}

test("pipeline: marks reach child spans, the baggage only when propagated", () => {
  marksExporter.reset();
  const baggageIds = [];
  pipeline("run-1", { name: "job", propagate: true }, () => {
    baggageIds.push(propagation.getActiveBaggage()?.getEntry("ctxflow.pipeline.id")?.value);
    agentTurn("bot", () => {});
  });
  pipeline("run-2", { name: "job2" }, () => {
    baggageIds.push(propagation.getActiveBaggage()?.getEntry("ctxflow.pipeline.id")?.value);
    agentTurn("bot", () => {});
  });
  assert.deepEqual(baggageIds, ["run-1", undefined]);
  const [propagated, local] = marksExporter.getFinishedSpans();
  assert.equal(attr(propagated, "ctxflow.pipeline.id"), "run-1");
  assert.equal(attr(propagated, "ctxflow.pipeline.name"), "job");
  assert.equal(attr(local, "ctxflow.pipeline.id"), "run-2");
  assert.equal(attr(local, "ctxflow.pipeline.name"), "job2");
});

test("pipeline: attempt and inputs need a step", () => {
  assert.throws(
    () => pipeline("run-1", { attempt: 2 }, () => {}),
    /inputs and attempt need a step/,
  );
  assert.throws(
    () => pipeline("run-1", { inputs: ["a"] }, () => {}),
    /inputs and attempt need a step/,
  );
});

test("the default keeps every mark out of the baggage", () => {
  marksExporter.reset();
  conversation("conv-1", { endUserId: "u1" }, () => {
    pipeline("run-1", () => {
      assert.equal(propagation.getActiveBaggage()?.getAllEntries().length ?? 0, 0);
      agentTurn("bot", () => {});
    });
  });
  const [turn] = marksExporter.getFinishedSpans();
  assert.equal(attr(turn, "ctxflow.end_user.id"), "u1");
  assert.equal(attr(turn, "ctxflow.pipeline.id"), "run-1");
});

test("conversation: propagate puts the id and the end user in the baggage, not the title", () => {
  conversation("conv-1", { endUserId: "u1", title: "T", propagate: true }, () => {
    const entries = Object.fromEntries(
      (propagation.getActiveBaggage()?.getAllEntries() ?? []).map(([k, e]) => [k, e.value]),
    );
    assert.deepEqual(entries, { "ctxflow.conversation.id": "conv-1", "ctxflow.end_user.id": "u1" });
  });
});

for (const kind of ["conversation", "pipeline"]) {
  const mark = (fn) =>
    kind === "conversation" ? conversation("conv-1", fn) : pipeline("run-1", fn);
  for (const asyncBlock of [false, true]) {
    test(`${kind}: an ${asyncBlock ? "async " : ""}error goes to the active span and opens none`, async () => {
      marksExporter.reset();
      const boom = new Error("boom");
      const failing = asyncBlock
        ? async () => {
            throw boom;
          }
        : () => {
            throw boom;
          };
      await markTracer.startActiveSpan("request", async (request) => {
        await assert.rejects(async () => mark(failing), /boom/);
        request.end();
      });
      const spans = marksExporter.getFinishedSpans();
      assert.equal(spans.length, 1);
      assert.equal(spans[0].status.code, SpanStatusCode.ERROR);
      const events = spans[0].events.filter((e) => e.name === "exception");
      assert.equal(events.length, 1);
      // The run (or conversation) is on the event, and the span carries the same mark.
      const markKey = kind === "conversation" ? "ctxflow.conversation.id" : "ctxflow.pipeline.id";
      assert.equal(events[0].attributes[markKey], kind === "conversation" ? "conv-1" : "run-1");
      assert.equal(events[0].attributes["exception.message"], "boom");
      assert.equal(events[0].attributes["exception.type"], "Error");
      assert.equal(spans[0].attributes[markKey], kind === "conversation" ? "conv-1" : "run-1");
      marksExporter.reset();
      await assert.rejects(async () => mark(failing), /boom/);
      assert.equal(marksExporter.getFinishedSpans().length, 0);
    });
  }
}

test("pipeline: the exception event has the run name and the type of OpenTelemetry (code before name)", () => {
  marksExporter.reset();
  const failure = Object.assign(new Error(""), { code: "E_SYNC" });
  markTracer.startActiveSpan("request", (request) => {
    assert.throws(
      () =>
        pipeline("run-1", { name: "crm-sync" }, () => {
          throw failure;
        }),
      /./,
    );
    request.end();
  });
  const [span] = marksExporter.getFinishedSpans();
  const [event] = span.events.filter((e) => e.name === "exception");
  assert.equal(event.attributes["ctxflow.pipeline.id"], "run-1");
  assert.equal(event.attributes["ctxflow.pipeline.name"], "crm-sync");
  assert.equal(event.attributes["exception.type"], "E_SYNC");
  assert.equal("exception.message" in event.attributes, false);
});

for (const [outerPropagates, innerPropagates] of [
  [false, false],
  [true, true],
  [false, true],
  [true, false],
]) {
  test(`conversation: same id reopens, another id inherits nothing (outer ${String(outerPropagates)}, inner ${String(innerPropagates)})`, () => {
    marksExporter.reset();
    const entries = () =>
      Object.fromEntries(
        (propagation.getActiveBaggage()?.getAllEntries() ?? []).map(([k, e]) => [k, e.value]),
      );
    let sameBaggage;
    let otherBaggage;
    conversation("c1", { endUserId: "u1", title: "T", propagate: outerPropagates }, () => {
      conversation("c1", { propagate: innerPropagates }, () => {
        sameBaggage = entries();
        agentTurn("same", () => {});
      });
      conversation("c2", { propagate: innerPropagates }, () => {
        otherBaggage = entries();
        agentTurn("other", () => {});
      });
    });
    const [same, other] = marksExporter.getFinishedSpans();
    assert.equal(attr(same, "ctxflow.end_user.id"), "u1");
    assert.equal(attr(same, "ctxflow.conversation.title"), "T");
    assert.equal(attr(other, "ctxflow.conversation.id"), "c2");
    assert.equal(attr(other, "ctxflow.end_user.id"), undefined);
    assert.equal(attr(other, "ctxflow.conversation.title"), undefined);
    assert.deepEqual(otherBaggage, innerPropagates ? { "ctxflow.conversation.id": "c2" } : {});
    assert.deepEqual(
      sameBaggage,
      innerPropagates ? { "ctxflow.conversation.id": "c1", "ctxflow.end_user.id": "u1" } : {},
    );
  });
}

test("conversation: the same id reopens from the incoming baggage", () => {
  marksExporter.reset();
  const incoming = propagation.setBaggage(
    context.active(),
    propagation.createBaggage({
      "ctxflow.conversation.id": { value: "c1" },
      "ctxflow.end_user.id": { value: "u1" },
    }),
  );
  context.with(incoming, () => {
    conversation("c1", () => agentTurn("same", () => {}));
    conversation("c2", () => agentTurn("other", () => {}));
  });
  const [same, other] = marksExporter.getFinishedSpans();
  assert.equal(attr(same, "ctxflow.end_user.id"), "u1");
  assert.equal(attr(other, "ctxflow.end_user.id"), undefined);
});

test("conversation: a local mark replaces the baggage conversation as a whole", () => {
  marksExporter.reset();
  conversation("c2", () => {
    const incoming = propagation.setBaggage(
      context.active(),
      propagation.createBaggage({
        "ctxflow.conversation.id": { value: "c1" },
        "ctxflow.end_user.id": { value: "u1" },
      }),
    );
    context.with(incoming, () => agentTurn("t", () => {}));
  });
  const [span] = marksExporter.getFinishedSpans();
  assert.equal(attr(span, "ctxflow.conversation.id"), "c2");
  assert.equal(attr(span, "ctxflow.end_user.id"), undefined);
});

/** Run `body` and return the warnings it logs, in a process that has not warned yet. */
function warningsOf(body) {
  _resetOnceWarnings();
  const messages = [];
  diag.setLogger(
    { warn: (m) => messages.push(m), error() {}, info() {}, debug() {}, verbose() {} },
    DiagLogLevel.WARN,
  );
  try {
    body();
  } finally {
    diag.disable();
  }
  return messages;
}

for (const vector of readVectors("source-modified-at").cases) {
  test(`source-modified-at: ${vector.name}`, () => {
    let attributes;
    const warnings = warningsOf(() => {
      attributes = sourceModifiedAtAttributes(vector.value);
    });
    assert.deepEqual(attributes, vector.expected.attributes);
    assert.equal(warnings.length, vector.expected.warns ? 1 : 0);
  });
}

test("source-modified-at: a valid Date is sent as toISOString, within the years 0001-9999", () => {
  const accepted = [
    "2026-03-04T05:06:07.000Z",
    "0001-01-01T00:00:00.000Z",
    "9999-12-31T23:59:59.999Z",
  ];
  const warnings = warningsOf(() => {
    for (const text of accepted) {
      assert.deepEqual(sourceModifiedAtAttributes(new Date(text)), {
        "ctxflow.source_modified_at": text,
      });
    }
    assert.deepEqual(sourceModifiedAtAttributes(undefined), {});
  });
  assert.deepEqual(warnings, []);
});

for (const [name, date] of [
  ["an invalid Date", new Date("not a date")],
  ["a year before 0001", new Date("0000-12-31T23:59:59.999Z")],
  ["a year after 9999", new Date("+010000-01-01T00:00:00.000Z")],
]) {
  test(`source-modified-at: ${name} is refused with a warning`, () => {
    let attributes;
    const warnings = warningsOf(() => {
      attributes = sourceModifiedAtAttributes(date);
    });
    assert.deepEqual(attributes, {});
    assert.equal(warnings.length, 1);
    assert.match(warnings[0], /ctxflow\.source_modified_at/);
  });
}

test("source-modified-at: refused values warn once per process", () => {
  const warnings = warningsOf(() => {
    sourceModifiedAtAttributes(new Date("not a date"));
    sourceModifiedAtAttributes("yesterday");
    sourceModifiedAtAttributes(7);
  });
  assert.equal(warnings.length, 1);
});
