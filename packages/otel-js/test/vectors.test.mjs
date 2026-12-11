// Tier 1: the language-neutral vectors of `config.json`, `identity.json`, `data-read.json`, `data-write.json`, `data-operation.json`, `plain-value.json`, `step.json`, `pipeline-block.json`, `text-hash.json`, `source-hash.json`, `as-id.json`, `chunk-text-hashes.json` and `chunk-id.json` (docs/sdk-spec.md, section 6).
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
  plainValueId,
  sourceHash,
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
    const { conversation_id: id, end_user_id: endUserId, title } = vector.args;
    const build = () => conversationContext(id, { endUserId, title }, ROOT_CONTEXT);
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
    const { pipeline_id: id, name, parent } = vector.args;
    const base = propagation.setBaggage(
      ROOT_CONTEXT,
      propagation.createBaggage(
        Object.fromEntries(Object.entries(vector.baggage).map(([k, value]) => [k, { value }])),
      ),
    );
    const build = () => pipelineContext(id, { name, parent }, base);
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

for (const vector of readVectors("pipeline-block").cases) {
  test(`pipeline block: ${vector.name}`, () => {
    const { pipeline_id: id, name, parent, attempt, propagate } = vector.args;
    const { expected } = vector;
    const options = { name, parent, attempt, propagate };
    if (expected.error !== undefined) {
      assert.throws(
        () => pipeline(id, options, () => undefined),
        (error) => error instanceof TypeError && argumentOf(error) === expected.error,
      );
      return;
    }
    writeExporter.reset();
    let inside;
    pipeline(id, options, () => {
      inside = Object.fromEntries(
        propagation
          .getBaggage(context.active())
          .getAllEntries()
          .map(([key, entry]) => [key, entry.value]),
      );
      dataWriteSpan("client.orders", ["1"], ["2"], () => undefined);
    });
    assert.deepEqual(inside, expected.baggage);
    const [child, block] = writeExporter.getFinishedSpans();
    assert.deepEqual({ ...block.attributes }, expected.block);
    const mark = Object.fromEntries(
      Object.entries(child.attributes).filter(([key]) => key.startsWith("ctxflow.pipeline.")),
    );
    assert.deepEqual(mark, expected.child);
  });
}

test("pipeline: inputs need a step, an attempt does not", () => {
  assert.throws(() => pipeline("run-1", { inputs: ["a"] }, () => undefined), TypeError);
  pipeline("run-1", { attempt: 2 }, () => undefined);
});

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
trace.setGlobalTracerProvider(
  new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter: writeExporter })] }),
);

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
    assert.equal(running.span.isRecording(), false);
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
