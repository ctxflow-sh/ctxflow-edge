// Tier 1: the language-neutral vectors of `config.json`, `identity.json`, `data-read.json`, `data-write.json`, `data-operation.json`, `text-hash.json`, `source-hash.json`, `as-id.json` and `chunk-text-hashes.json` (docs/sdk-spec.md, section 6).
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
  asId,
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
  sourceHash,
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
    // An SDK without int64 attributes drops a turn above 2**53-1 with the warning of an invalid turn.
    const expected = vector.int64_only
      ? { attributes: {}, warnings: ["ctxflow.turn"] }
      : vector.expected;
    assert.deepEqual(attributes, expected.attributes);
    assert.equal(warnings.length, expected.warnings.length);
    expected.warnings.forEach((key, i) => assert.ok(warnings[i].includes(key)));
  });
}

for (const vector of readVectors("identity").conversation) {
  test(`conversation: ${vector.name}`, () => {
    const {
      conversation_id: id,
      user_id: userId,
      session_id: sessionId,
      turn,
      title,
    } = vector.args;
    const build = () => conversationContext(id, { userId, sessionId, turn, title }, ROOT_CONTEXT);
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

test("chunk-text-hashes: one hash per text, empty where there is none", () => {
  for (const { texts, hashes } of readVectors("chunk-text-hashes").cases) {
    assert.deepEqual(chunkTextHashes(texts), hashes, JSON.stringify(texts));
  }
});
