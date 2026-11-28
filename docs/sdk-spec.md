# ctxflow SDK specification

What every ctxflow SDK does, whatever the language. The Python SDK (`ctxflow-otel`) is the reference: when this document and the Python code disagree, the code is the truth and this document is the bug. The executable part of the specification is the set of conformance vectors in `packages/semconv/src/ctxflow_semconv/conformance/`, generated from the Python code (`make gen`). An SDK in another language passes the same vectors.

An SDK is thin. It is an OpenTelemetry distribution: it reads its configuration, declares itself in the resource, puts the conversation and the user on every span, and exports the spans to ctxflow over OTLP. It does not hash, score or hide data. Prompts, answers, chunk text, tool results, ids and metadata leave as the app wrote them (ADR-016); the core or the collector compute what depends on them (usage: ADR-013, ADR-014).

Words: MUST, SHOULD and MAY are used as in RFC 2119.

## 1. Parts

| Part | What it does | New SDKs (JS, PHP) | Python |
|---|---|---|---|
| Config | Reads `CTXFLOW_*` from the environment and fails at start-up on an invalid value (section 2) | MUST | `Config.from_env` |
| Exporter defaults | Sets the `OTEL_*` exporter defaults that the user did not set (section 2.2) | MUST | `apply_env_defaults` |
| Resource | Adds `telemetry.distro.name` and `telemetry.distro.version` (section 3) | MUST | `CtxflowConfigurator` |
| Identity processor | Copies the identity keys from the baggage to every span at start (section 4.2) | MUST | `IdentityProcessor` |
| `conversation()` | Puts the identity keys in the baggage for a block of code (section 4.3) | MUST | `conversation` |
| Exporter | Sends the spans by OTLP/HTTP protobuf, batched (section 5) | MUST | `init`, `attach`, `ctxflow-instrument` |
| Baggage propagation | The W3C `baggage` propagator is on, so the identity crosses service boundaries (section 4.4) | MUST | `OTEL_PROPAGATORS` warning |
| MCP propagation | Trace context and baggage travel in MCP `params._meta` | MAY | `[mcp]` extra |
| Usage scoring | A `ctxflow.usage` span per turn | MUST NOT (the core computes it) | `UsageProcessor` |
| Item identity | `ctxflow.retrieval.item_ids`, `item_hashes`, `item_verifiable` on retrieval spans | MUST NOT (left to the core) | `ItemIdentityExporter` |
| Ingestion extras | `ingest.*` spans, chunk metadata, deterministic chunk ids | Python only | `[llamaindex]`, `[docling]`, `[unstructured]` |

Instrumentation of third-party libraries (an LLM client, a vector store, a framework) is outside this document: each SDK decides which libraries it covers. It MUST emit the attributes of `packages/semconv/registry` and MUST NOT invent attribute names.

An SDK reads a value of the wire (a baggage entry, an environment variable) with the rules of this document. It never throws from inside a span start or an export: a bad value there is dropped with a warning (section 4.2). Only start-up (config) and the `conversation()` helper fail loudly, because the developer wrote those values.

## 2. Configuration

### 2.1 `CTXFLOW_*` variables

The SDK reads the variables once, when it starts. A value is trimmed of surrounding Unicode white space (Python `str.strip()`, so U+00A0 is trimmed too; ASCII-only trims such as PHP `trim()` are not enough) before it is read. Any other `CTXFLOW_*` variable is ignored.

| Variable | Type | Default | Rule |
|---|---|---|---|
| `CTXFLOW_DETERMINISTIC_IDS` | flag | off | `1`, `true`, `on`, `yes` (any case) turn it on; every other value, empty or not, is off. Never an error. Used by the ingestion extras only. |
| `CTXFLOW_USAGE` | flag | on | `1`, `true`, `on`, `yes` are on; `0`, `false`, `off`, `no` are off; empty is on; any other value is an error that names the variable. |
| `CTXFLOW_USAGE_THRESHOLD` | number | `0.2` | A number in (0, 1], so 1 is valid and 0 is not. Empty is the default. Grammar after the trim, matching the whole text: `sign? ( digits ( "." digits? )? | "." digits ) ( ("e" | "E") sign? digits )?`, with `sign` = `+` or `-`, and `digits` = one or more digits with at most one underscore between two digits (`1_0` is 10; `1__0`, `_1`, `1_` and `1._5` are errors). A digit is any character of the Unicode category Nd, not only `0`-`9`, because that is what Python `float()` reads: `"٠.٥"` (Arabic-Indic) and `"０.５"` (full-width) are 0.5, and scripts may be mixed. Hexadecimal (`0x1`), trailing text (`0.5abc`), `inf`, `Infinity` and `nan` are errors, as are numbers out of range. JavaScript `Number()` / `parseFloat()` and PHP `(float)` accept other forms and read only ASCII digits: check the text against the grammar first (in PHP a regular expression with `\p{Nd}` and the `u` flag), map every digit to its value (`0`-`9`), then parse and check the range. The vectors in `config.json` include non-ASCII digits. An error names the variable. |
| `CTXFLOW_USAGE_RETRIEVAL_TOOLS` | set of names | empty | Comma-separated tool names. Each name is trimmed, empty items are dropped, case is kept, duplicates count once. |

The usage variables configure the Python usage scorer. An SDK without a scorer reads them for validation only (a typo in `CTXFLOW_USAGE` fails the same way in every language) or ignores them, as it documents. The vectors in `config.json` cover all four variables; an SDK checks the fields it implements.

These four are the only `CTXFLOW_*` variables an SDK reads. The collector and `ctxflow-otel check` read `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`; they are not SDK configuration (the SDK sends the key as an OTLP header, section 5).

### 2.2 `OTEL_*` variables

The standard OpenTelemetry SDK variables (service name, endpoint, headers, TLS files, propagators, resource attributes) are read by the OpenTelemetry SDK of the language, not by ctxflow. The ctxflow SDK sets these defaults when the variable is not set; a value the user set always wins:

| Variable | Default |
|---|---|
| `OTEL_TRACES_EXPORTER` | `otlp_proto_http` |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` |
| `OTEL_METRICS_EXPORTER` | `none` |
| `OTEL_LOGS_EXPORTER` | `none` |

Only traces are shipped. The defaults are in `config.json` (`otel_env_defaults`).

Three more `OTEL_*` variables change what the SDK does:

- `OTEL_SDK_DISABLED=true` (any case): the configurator installs nothing. In Python, `ctxflow-instrument` then runs without ctxflow, and `init()` raises `RuntimeError` (it cannot return a provider it did not install). An SDK SHOULD fail in `init()` the same way instead of returning a no-op silently.
- `OTEL_PROPAGATORS` set without `baggage`: the SDK logs a warning, because the identity will not cross service boundaries. It does not change the value.
- `OTEL_CONFIG_FILE` set (declarative configuration): in Python this is an error, because declarative configuration builds its own processors and the spans would leave without identity. An SDK that cannot support it SHOULD fail the same way.

## 3. Resource

Besides the `telemetry.sdk.*` attributes of the OpenTelemetry SDK, the SDK sets two resource attributes:

| Attribute | Value |
|---|---|
| `telemetry.distro.name` | The name of the SDK package, for example `ctxflow-otel` |
| `telemetry.distro.version` | The version of the SDK package |

The SDK sets these two when it installs the provider itself (`init()` on a process with no SDK provider, and auto-instrumentation). They are given as explicit resource attributes, so they win over the same keys in `OTEL_RESOURCE_ATTRIBUTES`: `OTEL_RESOURCE_ATTRIBUTES="telemetry.distro.name=mine"` still gives `ctxflow-otel`. The user has no ctxflow setting to change them. When the app owns the provider (`attach(provider)`, or `init()` finding an SDK provider already installed), the SDK does not touch the resource: no `telemetry.distro.*` is added and the provider keeps the resource it has. The service name is the user's (`OTEL_SERVICE_NAME`); the SDK does not invent one.

## 4. Conversation and identity

### 4.1 Keys

| Baggage key and span attribute | Constant | Type | Meaning |
|---|---|---|---|
| `gen_ai.conversation.id` | `GEN_AI_CONVERSATION_ID` | string | Conversation id (OTel GenAI name) |
| `session.id` | `SESSION_ID` | string | Conversation id (OpenInference name) |
| `user.id` | `USER_ID` | string | End user of the agent, as the app sends it |
| `ctxflow.turn` | `TURN` | int | Index of the turn in the conversation, 0 or more |

The baggage key and the span attribute have the same name. The constants come from the generated semconv of the language.

### 4.2 Identity processor

A span processor. On the provider the SDK creates it is installed before every other processor, so that the processors and the exporter see the identity; on a provider the app owns (`attach()`, or `init()` finding an SDK provider) it is added after the processors that are already there (section 5). On span start, it reads the four keys from the baggage of the parent context and sets them as attributes of the span:

- A string key is copied as it is: no trim, empty strings are kept. A value longer than 256 characters is not copied.
- The length is counted in Unicode code points, not in bytes or in UTF-16 units. A value of 256 emoji is valid in every language.
- `ctxflow.turn` is copied as an integer attribute when the baggage value is a string of ASCII digits (`[0-9]+`, at most 256 characters, leading zeros allowed) whose value is in [0, 2^63 - 1]. Any other value (sign, space, decimal point, non-ASCII digits, empty, too large) is not copied.
- Other baggage keys are never copied.
- A rejected value does not affect the other keys.
- A rejected value logs one warning per key and per identity processor instance (not one per span) that names the key and the reason, and shows the value cut to 64 characters.

A language without 64-bit integers MUST still read and write `ctxflow.turn` over the whole range (for example `BigInt` in JavaScript when the value is above 2^53), and a JSON reader of the vectors MUST decode such integers without loss, in the expected attributes and in the `conversation` arguments (JavaScript: a `BigInt` reviver or the source text; PHP: `JSON_BIGINT_AS_STRING`). The values come from incoming baggage, so they are only as trustworthy as the caller that sent them.

### 4.3 `conversation()`

A helper that puts the identity in the baggage for the duration of a block (a `with` block, a callback or a scope: whatever the language offers), and restores the previous context on exit. The arguments are the conversation id (required), the user id, the session id and the turn (optional).

- The inner block overrides the keys it sets and keeps the rest of the outer one.
- A key that is not passed is not touched.
- The values are validated when the helper is called, not when a span starts: a string must be non-empty, equal to its trimmed form and at most 256 characters; `turn` must be an integer in [0, 2^63 - 1] or a string of ASCII digits with a value in that range (`"3"` is accepted and the baggage keeps the text as passed; a boolean, a decimal number and other text are not). A bad value is an error that names the argument.
- The turn is written to the baggage as a decimal string.
- Concurrent tasks each see their own scope. In an async runtime, the helper uses the context mechanism of the runtime, not a global.

`identity.json` has the cases of both sides: `cases` (baggage to span attributes and warnings) and `conversation` (arguments to baggage, or the invalid argument).

### 4.4 Propagation

The baggage propagator MUST be active, so that an HTTP call (the `baggage` header) or an MCP call carries the identity to the next service, which copies it with its own identity processor. If `OTEL_PROPAGATORS` is set without `baggage`, the SDK warns (section 2.2).

## 5. Export

The SDK offers three levels of integration. A language offers the ones that fit it; all share one code path.

| Level | What the user writes | What the SDK does |
|---|---|---|
| Auto-instrumentation | Nothing in code (`ctxflow-instrument python app.py`) | A distro and configurator install the provider and the processors |
| `init()` | One line | Installs the tracer provider (idempotent, returns the provider) |
| `attach(provider)` | One line, for a provider the app owns | Adds the processors and an exporter to that provider (idempotent per provider) |

What `init()` installs when it creates the provider, in this order: the identity processor; (Python only) the usage processor; a batch span processor over an OTLP/HTTP protobuf exporter that reads the `OTEL_EXPORTER_OTLP_*` variables. Rules:

- `init()` called again returns the first provider. A different config in the second call is ignored, with a warning.
- If the global provider is already an SDK provider, the SDK adds its processors to it instead of replacing it, and warns. If it is another kind of provider, `init()` fails.
- `attach(provider)` leaves the other exporters of the provider as they are; they see the raw spans. It adds its processors after the ones the provider already has, so the identity attributes are set after those processors ran: they do not see the identity. The same holds for `init()` over an existing SDK provider.
- Spans are batched. Export errors are logged by the exporter, never thrown to the app (a `401` from a wrong key shows in the log only).

### 5.1 Topologies

The same SDK serves two topologies; only the environment changes.

| | A. SDK to collector to core | B. SDK to core |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://<collector>:4318` | The core URL |
| `OTEL_EXPORTER_OTLP_HEADERS` | none | `Authorization=Bearer%20<api key>` |
| API key in | the collector | every app that exports |

The SDK adds `/v1/traces` to the endpoint as every OTLP exporter does. The transport is OTLP/HTTP with protobuf bodies. gRPC and JSON bodies are not required.

### 5.2 Data

The SDK exports what the app and the instrumentation produced. It does not drop, hash, mask or sign content. If data must not leave the network, the user runs ctxflow self-hosted; there is no SDK switch for it. The attribute keys that carry content in other conventions (OpenInference, OTel GenAI, OpenLLMetry) are listed in the `DIALECTS` map of the generated semconv, for the components that need them (the core and the collector).

## 6. Conformance

An SDK is conformant when it passes:

1. **Vectors (tier 1).** The JSON files in `packages/semconv/src/ctxflow_semconv/conformance/`, language-neutral and generated from the Python reference (`tools/usage_vectors_gen.py`, run by `make gen`; `make gen-check` fails when a file is stale):

   | File | Cases | SDK part |
   |---|---|---|
   | `config.json` | Environment to config, or the variable that is invalid; `otel_env_defaults` | Config, exporter defaults |
   | `identity.json` | Baggage to span attributes and warnings; `conversation()` arguments to baggage or error | Identity processor, `conversation()` |
   | `text-hash.json`, `source-hash.json`, `chunk-id.json` | Hashes and ids | Ingestion extras, collector |
   | `usage-score.json`, `usage-turns.json` | Usage | Python SDK, collector, core |

   JSON readers MUST decode integers beyond 2^53 without loss (`ctxflow.turn` in `identity.json`, and `args.turn` of the `conversation` cases): JavaScript with a `BigInt` reviver or the source text, PHP with `JSON_BIGINT_AS_STRING`. The `notes` of each file say what is not obvious.

   A vector file changes only for a reason in the behaviour of the reference, never to make an implementation pass.

2. **Scenarios (tier 2).** The scenarios and goldens in `conformance/scenarios/`: the SDK, driven by a small program (a driver), exports the same normalized spans as the golden. Section 7.

3. **Generated semconv.** The constants of the language come from `packages/semconv/registry` through `tools/semconv_gen.py`, never typed by hand: Python (`ctxflow_semconv`), TypeScript (`@ctxflow/semconv`, built from `packages/semconv/generated/ts/semconv.ts`) and PHP (`packages/semconv/generated/php/Semconv.php`, class `Ctxflow\Semconv\Semconv`). In PHP an enum member is the constant `<ENUM>_<MEMBER>` (for example `ID_MODE_DETERMINISTIC`).

The generated files and the vectors are the contract between languages. Everything else in an SDK (naming, packaging, the way to open a scope) follows the habits of its language.

## 7. Scenarios and goldens (tier 2)

The vectors test pure functions. The scenarios test the whole SDK: a driver calls `init()` like a user, plays a script with the public API and the OpenTelemetry API, and exports by OTLP/HTTP to a stub. The stub normalizes what it received, and the result is compared with a golden file. The Python driver makes the goldens; a driver in another language gives the same JSON, or the SDK is wrong.

### 7.1 Layout

```
conformance/
  harness.py                    stub, normalization, driver runner (Python; `make gen` and tests use it)
  scenarios/
    schema.json                 JSON Schema (2020-12) of a scenario
    <name>.json                 a scenario
    <name>.golden.json          its golden: the normalized output of the Python driver
  drivers/<language>/
    driver.json                 how to run the driver
    ...                         the driver itself
```

`make gen` rewrites every golden with the Python driver (`python conformance/harness.py gen`). `make gen-check` plays every scenario again and fails, naming the file, when a committed golden differs. A golden changes only for a reason in the behaviour of the Python SDK, never to make another SDK pass.

### 7.2 Scenario

A UTF-8 JSON file that follows `schema.json`. Top level: `name` (the file name without `.json`), `description`, `env` and `steps`. A reader MUST decode integers beyond 2^53 without loss (the `turn` of a `conversation` step, section 6).

`env` maps variable names to strings. Only `CTXFLOW_*` and `OTEL_*` names are allowed, and not `OTEL_EXPORTER_OTLP_ENDPOINT` (the harness sets it).

`steps` is a list of steps, played in order. Each step is an object with an `op`:

| `op` | Fields | What the driver does |
|---|---|---|
| `conversation` | `id` (string), `user_id`, `session_id` (strings, optional), `turn` (integer, optional), `steps` | Runs the child steps inside `conversation(id, user_id, session_id, turn)` (section 4.3). A field that is absent is not passed. |
| `span` | `name`, `attributes` (object, optional), `steps` (optional) | Starts a span (kind INTERNAL) with these attributes, makes it the current span while the child steps run, ends it after them. |
| `retrieval` | `name` (default `retrieve`), `query` (optional), `documents`: list of `{id, text, score?}` | A span that is a leaf: attributes `openinference.span.kind` = `RETRIEVER`, `input.value` = `query`, and for the document at index `i` (from 0) `retrieval.documents.<i>.document.id`, `.document.content` and, if `score` is there, `.document.score` (a double). |
| `llm` | `name` (default `generate`), `model`, `prompt` (optional), `output` | A leaf span: `openinference.span.kind` = `LLM`, `llm.model_name` = `model`, `input.value` = `prompt`, `llm.output_messages.0.message.role` = `assistant` and `llm.output_messages.0.message.content` = `output`. An absent optional field gives no attribute. |

A `span` attribute value is a string, an integer (int64), a double, a boolean or an array of one of these; the driver keeps the JSON type. A `retrieval` or `llm` step is a span made with the attributes above and nothing else: the driver does not call an LLM library. Spans started by a step are children of the span that is current when the step runs, so nesting follows the nesting of the steps. The driver makes spans with a tracer named `ctxflow-conformance`.

### 7.3 Driver

A driver is a program in `conformance/drivers/<language>/` described by `driver.json`:

```json
{ "command": ["{python}", "run.py"], "profile": "full" }
```

- `command`: the program and its arguments. The harness appends the absolute path of the scenario as the last argument and runs the command with the driver directory as the working directory. The token `{python}` is the interpreter of the harness.
- `profile`: the normalization profile (section 7.4) the output of this driver is compared in: `full` for the reference (Python), `common` for an SDK that does not do what section 1 marks as Python only.

What the harness does for one run: it starts the stub on a free `127.0.0.1` port; it builds the environment of the driver as the environment of the harness without every variable whose name starts with `CTXFLOW_` or `OTEL_`, then adds the scenario `env`, then sets `OTEL_EXPORTER_OTLP_ENDPOINT` to the stub (`http://127.0.0.1:<port>`, without `/v1/traces`); it runs the driver (60 s limit); it normalizes the spans the stub received. A driver that exits with a code other than 0 fails the run and its standard error is shown.

What the driver does:

1. Reads the scenario file. It does not set environment variables: it runs with the one it was given, so the SDK reads it like in production (section 2).
2. Calls the SDK start-up as a user does (`init()` or the zero-code entry), with no arguments. It MUST NOT add exporters, processors, resource detectors (host, process) or resource attributes of its own.
3. Plays the steps.
4. Ends all spans, flushes and shuts the provider down (so that the batch of spans, and in Python the usage span, are exported), then exits with 0. It MUST NOT export more than the spans of the steps and the spans the SDK makes itself.

The stub accepts `POST /v1/traces` with an OTLP protobuf body (`Content-Type: application/x-protobuf`), plain or `gzip`/`deflate`; it answers 200 with an empty `ExportTraceServiceResponse`. Any other path, content type or encoding is an error response, so a driver that exports JSON or to the wrong path fails visibly. It keeps every request; the order of requests does not matter.

Standalone: `python conformance/harness.py run conformance/scenarios/rag-turn.json --driver python [--profile common] [--out file]` runs one scenario and prints (or writes) the normalized JSON.

### 7.4 Normalization

The output is the OTLP/JSON `ExportTraceServiceRequest` (protobuf JSON mapping; field names in lowerCamelCase, 64-bit integers as decimal strings, enums as numbers) of all requests merged, with these rules, applied in this order:

1. **Resource.** Requests are merged by identical resource. Dropped from the resource attributes: every `telemetry.sdk.*`, `telemetry.distro.version` (it changes with each release) and `service.instance.id` (random). `telemetry.distro.name` stays.
2. **Scope.** Only the scope `name` is kept (no version, no attributes). Scopes of a resource are sorted by name.
3. **Profile `common`** drops every span named `ctxflow.usage` and the attributes `ctxflow.retrieval.item_ids`, `ctxflow.retrieval.item_hashes` and `ctxflow.retrieval.item_verifiable` (section 1: Python only). `full` drops nothing.
4. **Span order.** Within a scope, by start time, then end time, then name. The times are used only for the order, then dropped.
5. **Time and noise.** Dropped everywhere: `startTimeUnixNano`, `endTimeUnixNano`, event `timeUnixNano`, every `dropped*Count`, `flags` and `traceState`.
6. **Ids.** Walking `resourceSpans`, `scopeSpans` and `spans` in the order of the output (after 1 to 4): each span's `traceId` is replaced by the order of first appearance as 32 lowercase hex digits (`00000000000000000000000000000001`, `...02`), and each `spanId` by its position as 16 hex digits (`0000000000000001`, `...02`). `parentSpanId` and the `traceId` and `spanId` of links are mapped with the same tables (an id that is not the id of an exported span gets the next number when first seen); a span with no parent has `"parentSpanId": ""`.
7. **Attributes** of every span, event and link are sorted by key (byte order of the UTF-8 key). Values keep their OTLP type: `intValue` and `doubleValue` are different, arrays keep their order.
8. **Fields.** A span has, in this order: `traceId`, `spanId`, `parentSpanId`, `name`, `kind` (number), `attributes`, `events`, `links`, `status` (the last three only when there is something to say; `status` is absent for UNSET).
9. **Text.** The reference writes it with two spaces of indent, no ASCII escaping, a final newline (`json.dumps(indent=2, ensure_ascii=False)`). The comparison between drivers is of the decoded JSON; only `make gen-check` compares text.

Two runs of one driver give identical output. Anything the driver or the SDK adds that is not in the golden is a difference, including a new resource attribute or span. A new attribute of the Python SDK therefore needs a new golden (`make gen`) and a new look at the other drivers.

### 7.5 Scenarios

| Scenario | Checks |
|---|---|
| `rag-turn` | A turn with a retrieval of three documents and an LLM answer; text attributes and the Python `ctxflow.usage` span |
| `conversation` | Scopes: no identity outside, inner overrides outer and keeps the rest, identity gone after |
| `identity` | All four identity keys, a turn above 2^53, a non-ASCII user id, children inherit |
| `resource` | `telemetry.distro.name` wins over `OTEL_RESOURCE_ATTRIBUTES`; service name and other attributes are the user's |

### 7.6 Replaying a golden (for the core)

A golden keeps the OTLP/JSON structure, so the core turns it back into an OTLP request by sending it as it is: `POST /v1/traces` with `Content-Type: application/json` and the golden as the body gives a valid `ExportTraceServiceRequest`. Only the times are missing: a replayer MUST add them before sending, as the number of spans `N` and the position `i` of the span in the whole file (from 0): `startTimeUnixNano = T0 + i * 1 ms` and `endTimeUnixNano = T0 + (2N - i) * 1 ms`, as decimal strings, where `T0` is a fixed instant (so a parent starts before its children and ends after them, and runs are repeatable). The ids are already valid (`traceId` 32 hex digits, `spanId` 16 hex digits, both non-zero).

To check usage in the core, send the golden `rag-turn.golden.json` without the span named `ctxflow.usage` (and with the `ctxflow.retrieval.item_*` attributes, as the SDK would send them, or without: the core does not need them), then compare the verdicts the core computes with that span, which stays in the file as the expected value: its attributes `ctxflow.usage.chunk_ids`, `scores` and `used_chunk_ids`, `method` and `threshold` are the reference for the turn.
