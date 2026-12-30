# ctxflow SDK specification

What every ctxflow SDK does, whatever the language. The Python SDK (`ctxflow-otel`) is the reference: when this document and the Python code disagree, the code is the truth and this document is the bug. The executable part of the specification is the set of conformance vectors in `packages/semconv/src/ctxflow_semconv/conformance/`, generated from the Python code (`make gen`). An SDK in another language passes the same vectors.

An SDK is thin. It is an OpenTelemetry distribution: it reads its configuration, declares itself in the resource, puts the conversation, the user and the pipeline on every span, and exports the spans to ctxflow over OTLP. It does not score or hide data, and it hashes only the plain values of a step (section 4.8) and the item texts of a selection step (section 4.10). Prompts, answers, chunk text, tool results, ids and metadata leave as the app wrote them; the core computes what depends on them.

Words: MUST, SHOULD and MAY are used as in RFC 2119. A ctxflow *pipeline* (section 4.8) is a run of work the application names, such as an ingestion or an ETL job. It is not the `service.pipelines` of the OpenTelemetry Collector (receivers, processors and exporters), and it is not a workflow of another tool.

## 1. Parts

| Part | What it does | New SDKs (JS, PHP) | Python |
|---|---|---|---|
| Config | Reads `CTXFLOW_*` from the environment and fails at start-up on an invalid value (section 2) | MUST | `Config.from_env` |
| Exporter defaults | Sets the `OTEL_*` exporter defaults that the user did not set (section 2.2) | MUST | `apply_env_defaults` |
| Resource | Adds `telemetry.distro.name`, `telemetry.distro.version` and `ctxflow.semconv.version` (section 3) | MUST | `CtxflowConfigurator` |
| Identity processor | Copies the identity and pipeline keys (`BAGGAGE_KEYS`) from the baggage to every span at start (section 4.2) | MUST | `IdentityProcessor` |
| `conversation()` | Marks the active span and the spans started in a block with the identity keys, and, with `propagate`, puts them in the baggage; it opens no span (section 4.3) | MUST | `conversation` |
| `prompt()` | Runs a block with the live version of a prompt downloaded from ctxflow, renders its text and marks the spans of the block; it opens no span (section 4.11) | MAY | `prompt`, `Prompt::start` (PHP) |
| Exporter | Sends the spans by OTLP/HTTP protobuf, batched (section 5) | MUST | `init`, `attach`, `ctxflow-instrument` |
| Baggage propagation | The W3C `baggage` propagator is on, so the identity crosses service boundaries (section 4.4) | MUST | `OTEL_PROPAGATORS` warning |
| MCP propagation | Trace context and baggage travel in MCP `params._meta` | MAY | `[mcp]` extra |
| Record reads | `data_read`: the `ctxflow.data.*` attributes of a read of records, and a helper that writes them on the current span (section 4.5) | MUST | `data_read`, `declare_data_read` |
| Record writes | `data_write`: the `ctxflow.data.*` attributes of a write of records, and a helper that runs a block inside a `data.write` span (section 4.6) | MUST | `data_write`, `data_write_span` |
| Declared operation | `data_operation`: the `ctxflow.data.operation` attribute (`read`, `write`, `update` or `delete`) of a tool or of one call, and a helper that writes it on the current span (section 4.7) | MUST | `data_operation`, `declare_data_operation` |
| `pipeline()` | Marks the active span and the spans started in a block with the pipeline keys, and, with `propagate`, puts them in the baggage; with a `step` it opens the step span (section 4.8) | MUST | `pipeline` |
| Step | `pipeline(step=...)`, `step(name)` (the same span inside a pipeline), `artifact()` and the rules of the values: the span `step <name>` with artifacts in and out, and the pure `step_attributes` and `plain_value_id` (section 4.8) | MUST | `pipeline`, `step`, `artifact`, `step_attributes`, `plain_value_id` |
| Chunk id | `chunk_id` / `chunkId`: the deterministic chunk id (C2), uuid5 of `source_id\|source_version\|chunker_version\|ordinal`; vector `chunk-id.json` | MUST | `chunk_id`, `chunkId`, `Hash::chunkId` |
| `conversation(turn=...)` | `conversation(id, turn=<agent>)` also opens the turn of that agent inside the marks, the same span as `agent_turn(<agent>)` (section 4.3) | MUST | `conversation` |
| Agent turn | A helper that runs a block as one agent turn: a span `invoke_agent <agent>` (`ctxflow.agent.operation` = `invoke`, `ctxflow.agent.name`) that is current inside; the block gets a turn object to set the question (`input.value`) and the answer (`output.value`) as plain text; an error marks the span and is rethrown | MUST | `agent_turn`, `agentTurn` |
| Tool call | A helper that runs a block as one tool call: a span `execute_tool <name>` (`ctxflow.tool.kind` = `tool`, `ctxflow.tool.name`, optional `ctxflow.tool.call_id`) that is current inside; status unset on success; an error marks the span and is rethrown (section 4.9) | MUST | `tool` |
| Selection step | A helper around a step that receives items and passes on only some of them: a span `retrieval.select` (section 4.10) | MAY | `selection` |
| Item identity | `ctxflow.retrieval.item_ids`, `item_hashes`, `item_verifiable` on retrieval spans | MUST NOT (left to the core) | `ItemIdentityExporter` |
| Source time | `ctxflow.source_modified_at`: when the document read by an `ingest.parse` span changed in its source system. A block that puts it on every span named `ingest.parse` started inside (in Python, on those the SDK opens), and the attribute for a span you write yourself. A span that has the key keeps it. Accepted: a native date with an offset, or an RFC 3339 string with offset; `null` means not known; any other value sends nothing and logs one warning per process; vector `source-modified-at.json` | MUST | `source_modified_at`, `source_modified_at_attributes`; `sourceModifiedAt`, `sourceModifiedAtAttributes` |
| Ingestion extras | `ingest.*` spans, chunk metadata, `delete_span` (the `ingest.delete` span, emitted by itself for LlamaIndex vector store deletes: with `ctxflow.chunks.ids` those chunks leave the index, without ids the whole document is marked as deleted in the source and its chunks stay until a delete names them; C1 names the source); no SDK emits `ingest.document` | Python only | `[llamaindex]`, `[docling]`, `[unstructured]` |

An `ingest.*` span is a step with a known name that handles one document. The generic step, with many inputs and outputs, is the `step` span of section 4.8 (`pipeline(step=...)`). With deterministic ids the source version is part of the chunk id (C2): a new version of a source gives new chunks, not new versions of the same chunk. The LlamaIndex extra makes one `ingest.chunk` span per source, after the parser returns and with a back-dated start, and it is never the current span: a `step` or a turn the application starts inside a parser does not nest under it.

Instrumentation of third-party libraries (an LLM client, a vector store, a framework) is outside this document: each SDK decides which libraries it covers. It MUST emit the attributes of `packages/semconv/registry` and MUST NOT invent attribute names.

An SDK reads a value of the wire (a baggage entry, an environment variable) with the rules of this document. It never throws from inside a span start or an export: a bad value there is dropped with a warning (section 4.2). Only the `conversation()`, `pipeline()`, `tool()`, `artifact()`, `output()` and `prompt()` helpers and start-up conflicts (for example a tracer provider that is already registered) fail loudly, because the developer wrote those calls.

## 2. Configuration

### 2.1 `CTXFLOW_*` variables

The SDK reads the variables once, when it starts. A value is trimmed of surrounding Unicode white space (Python `str.strip()`, so U+00A0 is trimmed too; ASCII-only trims such as PHP `trim()` are not enough) before it is read. The ingestion extras of the Python SDK also read `CTXFLOW_SOURCE_VERSION` and `CTXFLOW_SOURCE_ROOT`, at call time (see the package README). `prompt()` reads `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` at each download (section 4.11). Any other `CTXFLOW_*` variable is ignored.

| Variable | Type | Default | Rule |
|---|---|---|---|
| `CTXFLOW_DETERMINISTIC_IDS` | flag | off | `1`, `true`, `on`, `yes` (any case) turn it on; every other value, empty or not, is off. Never an error. Used by the ingestion extras only. |

`CTXFLOW_USAGE`, `CTXFLOW_USAGE_THRESHOLD` and `CTXFLOW_USAGE_RETRIEVAL_TOOLS` configured the usage scorer, which was removed in 0.2.2. No SDK reads them any more, whatever the value (never an error); the Python SDK logs one warning if one is set. The vectors in `config.json` include a case with all three set.

`CTXFLOW_DETERMINISTIC_IDS`, `CTXFLOW_SOURCE_VERSION`, `CTXFLOW_SOURCE_ROOT`, `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` are the only `CTXFLOW_*` variables an SDK reads (`CTXFLOW_SOURCE_VERSION` and `CTXFLOW_SOURCE_ROOT` only by the Python ingestion extras, the last two only by `prompt()`). The collector and `ctxflow-otel check` also read `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`. The export does not use them: the SDK sends the key as an OTLP header (section 5).

### 2.2 `OTEL_*` variables

The standard OpenTelemetry SDK variables (service name, endpoint, headers, TLS files, propagators, resource attributes) are read by the OpenTelemetry SDK of the language, not by ctxflow. The ctxflow SDK sets these defaults when the variable is not set; a value the user set always wins:

| Variable | Default |
|---|---|
| `OTEL_TRACES_EXPORTER` | `otlp_proto_http` |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` |
| `OTEL_METRICS_EXPORTER` | `none` |
| `OTEL_LOGS_EXPORTER` | `none` |

Only traces are shipped. The defaults are in `config.json` (`otel_env_defaults`). A value the user set for `OTEL_TRACES_EXPORTER` (`none`, `console`) wins in every language. `otlp_proto_http` is a Python name: an SDK whose OpenTelemetry SDK does not accept it (JavaScript) does not write it to the environment, and exports OTLP/HTTP protobuf when the variable is unset. Likewise the `OTEL_BSP_*` batch settings are honoured when the SDK builds the batch processor itself. The SDK shows the exporter's warnings (a `401`, an unreachable core) unless the app set its own diagnostics logger or `OTEL_LOG_LEVEL`.

Span attribute count. The OpenTelemetry default keeps 128 attributes per span and drops the rest, which a long chat passes. An SDK that builds the tracer provider sets no limit, unless the user set `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` or `OTEL_ATTRIBUTE_COUNT_LIMIT`: then that value applies, as in the OpenTelemetry SDK. PHP cannot say "unlimited" and uses `PHP_INT_MAX`. A provider the app built is never changed (`attach()`, `init()` over an existing provider, a `spanLimits` of its own): set the variable or the limits there. The receiver applies its own limits.

Three more `OTEL_*` variables change what the SDK does:

- `OTEL_SDK_DISABLED=true` (any case): the configurator installs nothing. In Python, `ctxflow-instrument` then runs without ctxflow, and `init()` raises `RuntimeError` (it cannot return a provider it did not install). An SDK MUST fail in `init()` the same way instead of returning a no-op silently, and its zero-code entry (`ctxflow-instrument`, `--import @ctxflow/otel/register`, the PHP autoload) MUST do nothing and let the app run.
- `OTEL_PROPAGATORS` set without `baggage`: the SDK logs a warning, because the identity will not cross service boundaries. It does not change the value.
- `OTEL_CONFIG_FILE` set (declarative configuration): in Python this is an error, because declarative configuration builds its own processors and the spans would leave without identity. An SDK that cannot support it SHOULD fail the same way.

## 3. Resource

Besides the `telemetry.sdk.*` attributes of the OpenTelemetry SDK, the SDK sets these resource attributes:

| Attribute | Value |
|---|---|
| `telemetry.distro.name` | The name of the SDK package, for example `ctxflow-otel`. Each SDK keeps the name of its own package; the goldens do not depend on it (section 7.4) |
| `telemetry.distro.version` | The version of the SDK package |
| `ctxflow.semconv.version` | The `SEMCONV_VERSION` of the generated semconv the SDK was built with: the version of the contract it writes. Every SDK MUST set it. The goldens keep it: a new `SEMCONV_VERSION` needs `make gen` |

The SDK sets these when it installs the provider itself (`init()` on a process with no SDK provider, and auto-instrumentation). They are given as explicit resource attributes, so they win over the same keys in `OTEL_RESOURCE_ATTRIBUTES`: `OTEL_RESOURCE_ATTRIBUTES="telemetry.distro.name=mine"` still gives `ctxflow-otel`. The user has no ctxflow setting to change them. When the app owns the provider (`attach(provider)`, or `init()` finding an SDK provider already installed), the SDK does not touch the resource: no `telemetry.distro.*` or `ctxflow.semconv.version` is added and the provider keeps the resource it has. The service name is the user's (`OTEL_SERVICE_NAME`); the SDK does not invent one.

The SDK adds no resource detector (host, process, OS, container, cloud). The resource of an SDK that installs the provider is `service.name`, the attributes of `OTEL_RESOURCE_ATTRIBUTES`, `telemetry.sdk.*`, `telemetry.distro.*` and `ctxflow.semconv.version`, and nothing else (the Python SDK also sets a random `service.instance.id`, which the conformance harness drops). An SDK whose OpenTelemetry distribution turns detectors on by default (the Node.js `NodeSDK` host, OS, process and service-instance detectors, with only the `OTEL_RESOURCE_ATTRIBUTES` and `OTEL_SERVICE_NAME` readers kept; the PHP SDK resource detectors) MUST turn them off.

## 4. Conversation and identity

### 4.1 Keys

| Baggage key and span attribute | Constant | Type | Meaning |
|---|---|---|---|
| `ctxflow.conversation.id` | `CONVERSATION_ID` | string | Conversation id |
| `ctxflow.end_user.id` | `END_USER_ID` | string | End user of the agent, as the app sends it |
| `ctxflow.pipeline.id` | `PIPELINE_ID` | string | Id of one run of a pipeline (section 4.8) |
| `ctxflow.pipeline.name` | `PIPELINE_NAME` | string | Name of the pipeline: a job name, never user text |
| `ctxflow.pipeline.parent_id` | `PIPELINE_PARENT_ID` | string | Id of the pipeline that started this one |

The baggage key and the span attribute have the same name. The constants come from the generated semconv of the language. The keys of this table are the ones marked `baggage: true` in the registry, in the order of the registry: the generated list `BAGGAGE_KEYS` has them, so a new baggage key needs no change in the code of the SDKs. The wrappers and helpers of the SDK write only `ctxflow.*` keys, with these exceptions: the content keys the helpers set (`input.value`, `output.value`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`) and `error.type`. The other names of the conversation and the user (`gen_ai.conversation.id`, `session.id`, `user.id`) are not written by the SDK; a receiver reads them as sources of the ctxflow keys. The turn index has no key: it is the rank of the turn by start time in the conversation. The instrumentations of third-party libraries (section 1) follow the convention of the library, for example GenAI.

### 4.2 Identity processor

A span processor. On the provider the SDK creates it is installed before every other processor, so that the processors and the exporter see the identity; on a provider the app owns (`attach()`, or `init()` finding an SDK provider) it is added after the processors that are already there (section 5). On span start, it reads every key of `BAGGAGE_KEYS` (the keys of section 4.1) from the baggage of the parent context and sets them as attributes of the span:

- Every key is a string and is copied as it is: no trim, empty strings are kept. A value of any length is copied: the SDK sets no length limit, the receiver does.
- Other baggage keys are never copied.
- After the baggage, the processor copies the process-local marks of a block (by default; the conversation keys, the pipeline keys and the prompt keys, sections 4.3, 4.8 and 4.11) and the process-local title. They win over the baggage values of the same key; the pipeline mark replaces the three pipeline keys as a whole.
- A rejected value does not affect the other keys.
- A rejected value logs one warning per key and per identity processor instance (not one per span) that names the key and the reason, and shows the value cut to 64 characters.

### 4.3 `conversation()`

A helper that runs a block (a `with` block, a callback or a scope: whatever the language offers) and marks the spans started inside it with the conversation, and restores the previous context on exit. The arguments are the conversation id (required), the user id and the title (optional), `propagate` and `turn` (optional). `conversation()` and `pipeline()` mark; a turn and a step each open a span.

- It opens no span. It sets the marks `ctxflow.conversation.id` and, when passed, `ctxflow.end_user.id` and `ctxflow.conversation.title`. The identity processor copies them to every span that starts inside the block, and the SDK writes the same keys on the span that is active when the block starts, if it records. A turn (`agent_turn`) or a step (`step(name)` or `pipeline(id, step=...)`) opened in the block is such a span. When no other span is active, that span starts a trace, so the turns of a conversation are separate traces that share `ctxflow.conversation.id`. When a span is already active (for example the server span of an HTTP request), the turn is its child and stays in the trace of that request. An exception in the block propagates unchanged. There is no span of its own, so if a span is active the exception is recorded on it (an `exception` event with `ctxflow.conversation.id`, and ERROR status); with no active span nothing is recorded. Code outside a step or a turn is observed only through the active span.
- First mark wins. The SDK does not write on the active span when that span already belongs to another conversation: when the block is inside a block of the same kind with another id (the process-local mark or the baggage), or when the SDK already marked that span with another conversation id. The same id writes again. `conversation()` and `pipeline()` are independent kinds: a span can have one of each.
- A block that marks no span logs one warning per helper and process, through the logger of the SDK (Python `logging`, JavaScript `diag.warn`, PHP the SDK log). A block marks a span when a span is active at the start, or when a span starts inside it. A span that is active but does not record (for example sampled out) counts as active, so it does not warn. A block with no active span that has a turn or a step inside does not warn; a root span that the sampler drops inside the block never reaches the identity processor, so that block warns. A block that reopens the enclosing id (the nesting rule below) shares the mark of the outer block. In PHP only the `conversation()` function warns, not the bare scope of `Conversation::start()`.
- `turn` (Python `turn="a"`, JavaScript `{ turn: "a" }`, PHP the named argument `turn: 'a'`) is the name of an agent. With it the block also opens the turn: the span `invoke_agent <agent>`, the same span as `agent_turn(<agent>)` inside `conversation(id)`, opened inside the marks, so it carries them. The block receives the turn (the object `agent_turn` gives: Python `set_input` and `set_output` on the value of `with`, JavaScript and PHP `setInput` and `setOutput` on the argument of the block), and an exception in the block is recorded on the turn span (an `exception` event, ERROR status, `error.type`) exactly as `agent_turn` does; the span that was active at the start is still marked and records the exception as above. The turn span is the mark, so the block does not warn. `turn` is validated like the other strings (a string, non-empty, equal to its trimmed form); a value that is not a string is an error that names `turn`. `agent_turn` stays as it is, for a turn that is not at the start of a conversation block.
- `propagate` (default false; Python `propagate=`, JavaScript `{ propagate }`, PHP `$propagate`) puts the conversation id and the end user in the baggage for the duration of the block, so the baggage propagator carries them to other services (section 4.4). The baggage travels in plain HTTP headers to every service the process calls, third parties too; the backend resolves the marks per trace from the spans, so downstream spans do not need them. By default the marks are kept in a process-local context key only: the spans of this process carry them and they go to the backend with the spans, but they are not in the baggage and never leave the process through a header. The conversation keys (`ctxflow.conversation.id`, `ctxflow.end_user.id`) leave the baggage for the duration of the block (the keys of other kinds, such as the pipeline, stay) and the outer baggage is restored when the block ends, also on an exception. The local mark replaces the conversation keys as a whole: a span inside takes both `ctxflow.conversation.id` and `ctxflow.end_user.id` from it and never fills a missing end user from a baggage that was attached inside the block (for example one extracted from incoming headers).

- Nesting. A block whose conversation id is the one of the enclosing conversation reopens it: it keeps the outer title and end user unless it passes its own. The enclosing conversation is the process-local mark, else the incoming baggage. A block with another id inherits nothing from the outer one, neither the title nor the end user, so no user is attributed to another conversation. This holds in both modes and across them (a default block inside a `propagate` one, and the reverse).
- The conversation keys of the baggage around the block never leak inside: they leave the baggage for the duration of the block, and only a block with `propagate` puts its own back.
- The values are validated when the helper is called, not when a span starts: a string must be non-empty and equal to its trimmed form. A bad value is an error that names the argument.
- Concurrent tasks each see their own scope. In an async runtime, the helper uses the context mechanism of the runtime, not a global.

`identity.json` has the cases of both sides: `cases` (baggage to span attributes and warnings) and `conversation` (arguments to baggage, or the invalid argument; they run with `propagate` true, plus cases of the default, which leaves the baggage empty).

- The baggage and the title of the outer block are back in place when an inner block ends.

Optional title (`ctxflow.conversation.title`). The helper of every SDK (Python, JS, PHP) takes an optional `title`. The title is free text (often user input), so the helper trims it with the trim function of the SDK and rejects only a title that is empty after trimming; the ids and the other keys are validated strictly (already trimmed). The title is NOT written to the baggage, because the baggage propagator would send it to other services and a title may name a person. It is kept in a process-local context key, with or without `propagate` (it is the one mark that is never in the baggage). A nested block with the same conversation id inherits it (a block with a different id starts without a title, as it does without the end user; an inner title always wins), and the identity processor copies it to `ctxflow.conversation.title` on each span started inside; an invalid value is skipped with one warning. A title found in incoming baggage is never copied.

### 4.4 Propagation

The baggage propagator MUST be active, so that an HTTP call (the `baggage` header) or an MCP call carries the identity to the next service, which copies it with its own identity processor. If `OTEL_PROPAGATORS` is set without `baggage`, the SDK warns (section 2.2).

Mixed fleets. A service on an SDK older than 0.3 does not copy the `ctxflow.pipeline.*` keys: it takes no error, and its spans lose the pipeline. The pipeline id is not put in the conversation id, so the older SDK cannot confuse it with a conversation.

The baggage decoders differ in a detail: Python decodes a value with `unquote_plus().strip()`, so the header `baggage: ctxflow.end_user.id=John+Smith` gives `John Smith`; the OpenTelemetry PHP propagator uses `rawurldecode` and does not strip, so the same header gives `John+Smith` (a `+` stays a plus, and spaces at the ends stay). The vectors start from the decoded baggage, so they do not cover this; it is a platform difference of the OpenTelemetry propagators, not something the SDK changes.

### 4.5 Record reads (`data_read`)

A tool that returns records (a row of a table, a resource of an API) declares which ones it returned, with ids and versions, never with the content. The helper of every SDK (Python `data_read`, JS `dataRead`, PHP `DataRead::attributes`) is a pure function that returns the C7 attributes of the read. A second helper (`declare_data_read`, `declareDataRead`, `DataRead::declare`) writes them on the current span, which is the span of the tool. It does not start a span and does not parse the tool result: the app says what it read.

Arguments: `kind` (`sql` or `api`), `source` (a table or an endpoint template such as `client.customers` or `GET /customers/{id}`), `ids`, `versions` (optional, same order as `ids`) and the optional `status`, `row_count`, `truncated` and `title` (written as `ctxflow.source_title`). The output uses `ctxflow.data.kind`, `.source`, `.record_ids`, `.record_versions`, `.status`, `.row_count` and `.truncated`. The SDK never writes the deprecated `record_tags`, `result_hash` and `query_hash`, and it calculates no hash.

Malformed input is never an error: the SDK leaves it out.

| Input | Output |
|---|---|
| `source` empty or not text | No attributes (without a source there is no record reference) |
| `ids` not a list | `record_ids` is `[]` |
| An id or version that is not a string or an integer | `""` in the same position: the core skips it and the other ranks do not move |
| An integer id or version | Its decimal digits |
| A string id or version | As it is: no trim, no case change |
| A repeated id | Kept: the core keeps the first position |
| `versions` absent or null | No `record_versions` |
| `versions` of another length than `ids` | Passed as they are, never padded: the core then reads no version |
| `kind` or `status` outside the enums; `row_count` that is not an integer >= 0; `truncated` that is not a boolean | Left out |
| `title` empty once trimmed | Left out; otherwise it is trimmed |

Ids and versions are strings or integers in the int64 range; send a larger number as a string (PHP cannot hold it as an integer, and a JavaScript number is exact only up to 2^53 - 1: use a string or a `BigInt`). A date or any other object is not an id: convert it to a string first (for example an ISO 8601 text).

An aggregate (`COUNT(*)`) has no primary key: pass an empty `ids`, do not invent an id.

Privacy: ids leave as the app declares them, as chunk ids and source ids do: the SDK does not hash or hide them. If a key is personal data (an email, a national id), pass a surrogate id (a row id, a UUID) instead.

### 4.6 Record writes (`data_write`)

A record that changes in the client system is declared by whoever wrote it: the app, or the ETL that loads the data. One `data.write` span carries a list of records, with their new versions, never their content. The helper of every SDK (Python `data_write`, JS `dataWrite`, PHP `DataWrite::attributes`) is a pure function that returns the C7 attributes of the write. A second helper (`data_write_span`, `dataWriteSpan`, `DataWrite::span`) runs a block inside a `data.write` span with them; an exception in the block marks the span as an error and propagates. Call it after the write, with the new versions. The SDK does not read or probe the system that holds the records.

Arguments: `source` (a table or an endpoint template, as in `data_read`), `ids` and `versions` (optional, same order as `ids`). The output uses `ctxflow.data.source`, `.record_ids` and `.record_versions`; there is no `kind`, `status`, `row_count`, `truncated` or title.

Malformed input follows the table of section 4.5 for `source`, `ids` and `versions`: it is never an error, and the SDK leaves it out or keeps the position with `""`. An integer id or version is its decimal digits, a string is kept as it is, and versions are never padded.

Privacy: the same as for reads. Source, ids and versions leave as the app declares them; the content of a record never does. If a key is personal data, pass a surrogate id.

### 4.7 Declared operation (`data_operation`)

A tool or a call can state what it does to the client system: `read`, `write`, `update` or `delete`. The helper of every SDK (Python `data_operation`, JS `dataOperation`, PHP `DataOperation::attributes` or the function `dataOperation()`) is a pure function that returns the `ctxflow.data.operation` attribute. A second helper (`declare_data_operation`, `declareDataOperation`, PHP `DataOperation::declare` or the function `declareDataOperation()`) writes it on the current span. It does not start a span and does not look at the call: the app says what it does.

The declaration belongs to the span that carries it. On a tool it is what the tool states: the receiver shows it next to what the calls of the tool do, and the child spans do not inherit it. To state the operation of one specific call (for example a `POST /graphql` that only reads, or a tool that wraps a stored procedure), the attribute goes on that call's own span: with auto-instrumentation, through the request or span hook of the instrumentation (the READMEs show examples), or on a span the app starts.

Malformed input is never an error: a value that is not exactly `read`, `write`, `update` or `delete` (other text, other case, a padded or empty text, a value that is not text, null) gives no attributes.

### 4.8 Pipelines and steps

A step is one named unit of work of a job that has artifacts in and out: an OCR, a split of a document into chunks, a merge, an embedding in pairs. A pipeline groups the steps of one run. A pipeline marks the spans of a run, as a conversation marks the spans of a dialogue; a step is a span with the step attributes, as a turn is a span. The helpers (Python `pipeline`, `artifact`; JS `pipeline`, `artifact`; PHP `pipeline()`, `Pipeline::start`, `artifact()`) are MUST for every SDK, and so is the helper `step()` (Python `step`; JS `step`; PHP `step()`, `Pipeline::step`).

`step(name, inputs, attempt, propagate)` (Python `step(name, inputs=(), *, attempt=None, propagate=False)`, JavaScript `step(name, { inputs, attempt, propagate }, fn)`, PHP `step($block, $name, $inputs, $attempt, $propagate)`) runs a block as a step of the pipeline around it. Inside a `pipeline(id)` block (the process-local mark, else the pipeline of the incoming baggage) it opens the same span as `pipeline(id, step=name, inputs=inputs, attempt=attempt)`: the name `step <name>`, the same attributes (the pipeline keys, name and parent included), inputs, outputs, truncation and error behaviour, and the same object for `output()`. Outside any pipeline it still opens the span `step <name>` with the step attributes and no `ctxflow.pipeline.*` key, and logs one warning per helper and process, through the logger of the SDK as in section 4.3, that the step belongs to no run because there is no pipeline id. `step` is validated like the pipeline name and an error names `name`. A pipeline id that comes from the baggage is not trusted: one that fails the validation of an id (section 4.3) counts as no pipeline, so the step opens with no `ctxflow.pipeline.*` key (the pipeline keys of the baggage leave the context of the span) and logs the same warning, and it never throws about an argument the caller did not pass. `step()` does not inherit `propagate` from the enclosing pipeline: it takes its own `propagate` argument (Python `propagate=`, JavaScript `{ propagate }`, PHP `$propagate`; default false), forwarded as `pipeline(id, step=..., propagate=...)` does. With the default it puts nothing in the baggage and removes the three pipeline keys from the baggage for the duration of the block, even when the enclosing pipeline was opened with `propagate`; pass `propagate` to put the pipeline keys in the baggage for the step. The spans inside carry the pipeline keys from the process-local mark either way. `pipeline(id, step=...)` stays as it is.

`pipeline(id, name, parent, step, inputs, attempt, propagate)` runs a block. Without a `step` it opens no span: it marks the spans started inside it with the pipeline keys `ctxflow.pipeline.id`, `ctxflow.pipeline.name` and `ctxflow.pipeline.parent_id` (section 4.1; the last two only when there are), and the identity processor copies them to each of them. The SDK writes the same keys on the span that is active when the block starts, if it records, so a job that fails before its first step still has a span with the run id. As in section 4.3, the first mark wins: a block inside the step of another pipeline leaves that step with its own pipeline id, and a block that marks no span logs one warning per process. With a `step` it also opens the step span (kind INTERNAL, tracer of the SDK), named `step <step>` (`STEP_SPAN_FMT`, below), which is current while the block runs and carries the same keys. A step is a span, so with no other span active it starts a trace: the steps of one pipeline are separate traces that share `ctxflow.pipeline.id`. With a span already active (for example an HTTP request) the step is its child.

- `id` is required; `name` and `parent` are optional. Every value is validated like the strings of `conversation()` (non-empty, equal to its trimmed form); `parent` equal to `id` is an error that names `parent`.
- The pipeline of a block is kept in a process-local context variable, always, whatever `propagate` says. The parent is `parent` if given; else the pipeline id of the enclosing `pipeline` block of the same process, when it is another id; else, when there is no such block, the pipeline id of the baggage outside the block (a pipeline of an upstream service), when it is another id; else none. The same id as the one outside reopens that pipeline: it keeps its parent and its name unless they are passed. The name is kept only with the same id; another id starts without one.
- `propagate` (default false) puts the three keys in the baggage for the duration of the block (a `ctxflow.pipeline.name` or `ctxflow.pipeline.parent_id` the block does not have is removed from the baggage), as section 4.3 says for the conversation, with the same warning about plain headers. By default the keys are kept in the process-local mark only: the spans of this process carry them, the baggage does not, and the block does not inherit the outer pipeline: the three pipeline keys are removed from the baggage for the duration of the block, so the spans inside carry the pipeline of this block and no key of the outer one (the keys of other kinds stay). `data_write_span` and `ingest_span` take the pipeline id, name and parent together from the process-local mark, never from the baggage.
- An exception in a block with a `step` marks the step span as an error (the description is the message of the exception, without its type), records an `exception` event and propagates. In a block without a `step` it propagates unchanged and, if a span is active, is recorded on it (an `exception` event and ERROR status). The run id `ctxflow.pipeline.id` (and `ctxflow.pipeline.name`, if set) goes on the `exception` event as well as on the span, so the error stays tied to its run and the run counts as failed. With no active span nothing is recorded and no span is created.
- Between processes the application passes the pipeline id in the payload of the job and opens `pipeline(id)` in the worker, or `pipeline(child_id, parent=id)` for a child pipeline.
- The name may travel in the baggage, unlike `ctxflow.conversation.title` (section 4.3). The title of a conversation may name a person, so it stays in the process. The name of a pipeline is the name of a job (`crm-sync`), with low cardinality: it is never user text or personal data, and it has to reach the worker that opens the pipeline in another service.
- `data_write_span` (every SDK that has it) and `ingest_span` (Python) write `ctxflow.pipeline.id` on their span when they run inside a `pipeline` block of the same process. A value passed by the caller wins.

With a `step`, the span is a step: one named unit of work with artifacts in and out. `step` is validated like the pipeline name and goes in `ctxflow.step.name`; the receiver recognizes a step by that attribute on a span that also carries `ctxflow.pipeline.id`, not by the name of the span. `ctxflow.step.name` is never written to another span (not in the baggage).

- `inputs` and `attempt` need a `step`: without it they are an error that names `inputs`. `output()` of a pipeline without a step is an error that names `output`.
- Inputs go on the span when it starts. The block declares the outputs with `output(value, derived_from)` on the object the pipeline gives to the block; the outputs and their derivation go on the span when it ends, also when the block fails. The outputs declared before a failure are written.
- `output()` after the step ended is an error that names `output`. In JavaScript the step ends when a block that returns a promise settles, so it is an error after that too.
- `attempt` is an integer from 1 and is written only if the application passes it; the SDK does not count retries. Temporal gives it as `attempt`, Celery as `request.retries + 1`.
- A step is used once. Python: `with pipeline(id, step=...) as p:` and `async with` (`p.span` is the step span; a pipeline without a step has none); JavaScript: a block that returns a value or a promise and receives the pipeline object (`run.span` is `undefined` without a step); PHP: a callable that receives the `Pipeline`, or `Pipeline::start()` and `end()` (`end($error)` marks the error, the second call does nothing). A bad argument fails where the call is written, not when the span ends.

A value of a step (an input, an output or an element of `derived_from`) is a plain value or an artifact:

| Value | Id | `basis` |
|---|---|---|
| Text of 1 to 256 code points | The text as it is: no trim, no change of case | `value` |
| Text of more than 256 code points | `content_hash(text)` (64 hex) | `value_hash` |
| Bytes of 1 byte or more (`bytes`, `bytearray`, `memoryview`; JS `Uint8Array`; PHP `Bytes`) | `source_hash(bytes)` (64 hex) | `value_hash` |
| Integer in [-2^63, 2^63 - 1] (JS: a safe integer `number` or a `bigint`) | Its decimal digits | `value` |
| `artifact(kind, id, hash)` | The `id` as declared; `kind` and `hash` go to their lists | `declared` |

Anything else is an error that names the argument: empty text or bytes, text of more than 256 code points that normalizes to nothing, a boolean, a decimal, null, a list, an object, an integer outside int64. A PHP `string` that is not valid UTF-8 is an error too: wrap bytes in `Bytes`, because a PHP string does not say whether it is text or bytes. `kind` is `[a-z][a-z0-9_.-]{0,63}` (a change of case would split one artifact in two); `id` is non-empty text, as it is, or an integer; `hash` is the version of the artifact, non-empty text.

A text of more than 256 code points is never joined by id, only by hash: `content_hash` is the hash of `ctxflow.chunks.text_hashes` and `ctxflow.retrieval.item_hashes`. Bytes join `ctxflow.source_hash`. To treat a text as a document, pass its bytes. These are the only hashes the SDK computes (with the item texts of a selection step, section 4.10), and they are of a value the application passed to a step; the text itself never leaves.

Inside a step an artifact is its `(kind, id)`, and a plain value has the empty kind. A repeated input keeps its first position; a repeated input with another hash is an error that names `inputs`. A repeated output merges its derivation into the first one (the union, in order of first appearance); with another hash it is an error that names `value`. `derived_from` is a non-empty list of inputs of the step (the same `(kind, id)`), or absent for every input; a value that is not an input, or an empty list, is an error that names `derived_from`. An output may be an input too (an embedding in pairs).

Wire. The attributes are in `packages/semconv/registry/c8-pipeline.yaml`. The lists are parallel arrays: position `i` of `ctxflow.step.input_ids`, `input_kinds`, `input_hashes` and `input_basis` is the same input, and the same for the `output_*` lists.

- `*_ids` and `*_basis` are written whenever the list is not empty. `*_kinds` and `*_hashes` are left out when every entry is empty. An empty list is not written.
- The derivation uses two `int[]` attributes: `ctxflow.step.output_derived_counts[i] = k` means that output `i` takes the next `k` indexes of `ctxflow.step.output_derived_from`, which holds indexes into the input lists (from 0) in the order of the outputs. A count of 0 is every input. When every count is 0, neither attribute is written.
- There is no `drop()` call: the receiver computes the dropped inputs (a deduplication). An input is dropped only if some output has an explicit derivation and no output, explicit or by default, covers it.

Size. The SDK sets no limit on the lists: they leave whole, and the receiver applies its own limits (for example it refuses an OTLP body over 5 MiB, which loses the whole batch; a step with 10000 hashed artifacts per side is about 3 MB). Only the pure `step_attributes` builders take an optional `max_items`, for a caller that wants to cut: the entries after it are left out and `ctxflow.step.truncated = true` is written. An output whose whole derivation does not fit, or that derives from an input that was left out, is left out with the outputs after it: a derivation is never written in part. With `ctxflow.step.truncated` true the receiver must not infer dropped inputs, because the inputs that only covered the outputs left out look uncovered. A larger job is split by the application into several steps with the same name, in batches (for example an embedding of 2048 texts at a time). A `413` from the receiver is fixed with smaller steps or a smaller `maxExportBatchSize` of the batch processor. Span events are not used: the receiver does not read them.

The vectors of this section are `plain-value.json`, `step.json` and the `pipeline` cases of `identity.json` (section 6); the scenario is `pipeline` (section 7.5).

### 4.9 Tool call (`tool`)

A helper for the tool calls that no instrumentation traces (for example the tools of an app that uses a library that traces only the model calls). Python `tool(name, call_id=None)` is a context manager (`with` or `async with`) and a decorator of a plain sync or async function; JavaScript `tool(name, [options], fn)` (`options.callId`, as `step(name, [options], fn)`) runs `fn` and returns what it returns; PHP `tool(callable $block, string $name, ?string $callId = null)` does the same.

- It opens the span `execute_tool <name>` (kind INTERNAL), current while the block runs, with `ctxflow.tool.kind` = `tool`, `ctxflow.tool.name` = `name` and, when given, `ctxflow.tool.call_id` (the id the model gave to the call). It writes no `gen_ai.*` key.
- When the block returns, the status stays unset (a receiver shows a finished span with no error as ok). It does not write the arguments or the result: the app can set `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result` on the current span.
- An exception (a throw, or a rejection of the promise the block returns) is recorded on the span (an `exception` event, ERROR status with the message, `error.type`: the class of the exception) exactly as `agent_turn` does, the span ends and the exception propagates unchanged. If the block returns a promise (JavaScript), the span ends when it settles.
- `name` and `call_id` are validated when the helper is called, like the strings of section 4.3: a string, non-empty, equal to its trimmed form. A bad value is an error that names the argument. A Python decorator also raises `TypeError` for a generator function, an async generator function or an object whose `__call__` is async: the span would end before the work does.

### 4.10 Selection step (`selection`)

A helper for any step of the application that receives retrieved items and passes on only some of them (a reranker, a decision model, a filter, a cut to a token budget). Python `selection(name, reason=None, *, items=None, source=None, key=None)` is a context manager (`with` or `async with`) with `keep(items)`, and a decorator of a plain sync or async function: the step received the first argument (not `self` / `cls`; `items="name"` names another parameter) and kept what the function returns.

- It opens the span `retrieval.select` (`RETRIEVAL_SELECT_SPAN`, kind INTERNAL), current while the block runs, with `ctxflow.tool.kind` = `select`, `ctxflow.selection.name` and, when given, `ctxflow.selection.reason` and `ctxflow.data.source` (`source`: the items are records of that data source). `name`, `reason` and `source` are validated like the strings of section 4.3.
- What the step received, read when the block starts, goes in `ctxflow.selection.input_*`; what it kept in `ctxflow.retrieval.item_*`. An item is a string or a number on its own (an id), or anything with `node_id`, `id_` or `id` (attribute or key) or a text (`text`, `content`, `page_content`; an empty or blank field is skipped). JavaScript and PHP also read `nodeId` and `pageContent`. An entry that is a list or a plain tuple of two, whose second member is a number (not a boolean) and whose first is not a list or a plain tuple, is a pair: id, text and metadata from the first, score from the second; `key` gets the entry. When `node` is an object or a mapping, the item is a wrapper: id, text and metadata come from the node and the score from the wrapper. `key(item)` gives the id instead. A normal integer, 64-bit ids included, is its digits, and so is a whole float up to ±(2^53−1) (`2.0` is `"2"`); any other float is not an id. Blank means empty after the normalization of the text hash (Unicode `White_Space`).
- Without `key`, a string on its own is an id, but a text never leaves as one: with a line break (LF, CR, VT, FF, FS, GS, RS, NEL, U+2028, U+2029) or more than 256 characters it is a text (empty id, only its hash, one warning per process that points to `key`). With `key`, a string on its own is the text of the item: its hash is always sent, also when `key` gives no id. A number has no text. An id from `key` or from the id field of an item is not affected.
- The lists of ids, hashes and metadata are always parallel (`""` without id or text, `{}` without metadata), and the kept items also have `item_verifiable`. An entry that cannot be read (null, a boolean, an object with no known field) keeps its place with `""`, `""`, `{}` and not verifiable. The hash is the sha256 of the normalized text (the text is not written). Metadata is only the source keys of `metadata` (`ctxflow.source_id`, `.source_version`, `.source_hash`, `.chunker_version`, `.embed_model`; a number is sent as a string; the exponent format of very large or small floats is not part of the contract). A list of scores is written only when every item of it has a score that can be converted: a list of doubles cannot have gaps. There is no cap on the number of items.
- A string or a number on its own in `keep()` is first looked up among the received ones, by value and then by id (the same id twice: the last one), and takes the hash, score and metadata of that item. One that matches none, when the step received items and none of them was a string or a number on its own: a string is read as a text, so it is the received item with the same text hash (the last one if several), with its id, score and metadata, or else it has an empty id and only its hash; a number is an id. In the other cases it is an item and goes through `key`; without `key`, when what was given as received is not a list of items, a string has an empty id and only its hash.
- When `key` raises on an entry, only that entry is empty (`""`, `""`, `{}`, not verifiable, also for a string); the others are written, and one warning is logged.
- `keep()` may be called more than once and adds up. An empty list of `item_ids` means that the step kept nothing. Without `keep()`, or with a value that is not a list or a tuple of items (one with a list or a tuple among its entries that is not a pair, such as `(items, reason)`, is not, and neither is a named tuple as the whole value; a named tuple as an entry is an object, read by attribute. What was received then gives no `input_*`), the span has no `item_ids` and one warning is logged. A whole value of exactly two entries whose first is an object and whose second is a number is one pair and not a list of items (a document with its score must be inside a list); with a string, a number or null first it is a list of two entries.
- An exception is recorded as in section 4.9 and propagates unchanged; the span has no `ctxflow.retrieval.item_*`. The helper never changes what the function gets or returns, and a failure to read the items never breaks the application.
- An SDK may make the same span for the steps of a library, with no code of the application. Python does it for the LlamaIndex node postprocessors (name: the class of the postprocessor). That span is added after the call, with the times of the call, and is never current; the step of a postprocessor called inside another one is its child, while the outer call runs and in the same trace; a call gets none only when another exported span is known to hold it (an instrumented reranker with exactly those input and output documents, a `selection` of the application inside the call with the same input and the same kept items, or one around the call with the same input; same text hashes or ids in the same order).

### 4.11 Prompts (`prompt`)

`prompt(name, key=None, fallback=None)` runs a block with the live version of a prompt that is managed in ctxflow. A prompt can have several live versions, each with a share of the conversations. The server has to support prompt download. The block receives an object with `name`, `version` (null with the fallback), `text` and `render(**variables)`.

```python
with ctxflow_otel.conversation("conv-42"):
    with ctxflow_otel.prompt("support-answer", fallback=LOCAL_TEXT) as p:
        client.chat.completions.create(
            model="gpt-5", messages=[{"role": "system", "content": p.render(product="Acme")}]
        )
```

`name` matches `^[a-z0-9][a-z0-9._-]{0,127}$`. `key` follows the rules of the strings of `conversation()`. `fallback` is text. A bad argument is an error that names it, also with a fallback.

**Where it downloads from.** The same variables as `ctxflow-otel check`:

- `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`, when both are set (an app that exports through a collector needs them): `GET {endpoint}/v1/prompts/{name}` with `Authorization: Bearer {key}`. A query string of the endpoint stays, as in `check`.
- Else the OTLP traces endpoint and its `Authorization` header (section 2.2), when the URL ends in `/v1/traces`, which becomes `/v1/prompts/{name}`. The OTLP TLS files apply.
- With neither, the download has failed.

**The request** makes no span and carries no trace header and no baggage of the application. A redirect is never followed, so the key does not go to another host. The answer is `{"name", "seed", "variants": [{"version", "weight", "text"}]}` with an `ETag`; a later request sends it in `If-None-Match`, and `304` keeps the copy.

**A failed download** is: no answer in time; any status other than 200 and 304; a `304` when there is no copy; a body over 16 MiB; or a body that is not a JSON object with a text `seed` and at least one variant, where each variant has a text `text`, an integer `version` from 1 to 2147483647 that is not repeated and an integer `weight` from 1 to 100, and the weights sum 100. The `name` of the body is not compared.

**The copy** is kept in memory per process and name for 60 seconds. At most 1,000 names are kept; the one used longest ago leaves first, with its copy and its warnings.

- A fresh copy makes no request. An older one is served at once and refreshed in the background, one request at a time per name, only because the application asked for the prompt. The refresh does not delay or break the application, does not keep the process alive and works after a fork.
- With no copy, the first use waits for the download, 2 seconds at most. Many first uses at the same time make one download. In an async runtime (`async with`) the wait does not block the event loop.
- The 2 seconds are for the whole download, a slow body included. After them the connection is closed and nothing of that download stays alive (the name resolution of the system cannot be stopped; it ends by itself).
- A failed download leaves the last copy. With no copy the block takes `fallback`, or raises an error without one.
- After a failed first download the next one is tried 10 seconds later at the earliest; until then a block takes the fallback (or the error) at once. After a failed refresh the next one is 60 seconds later.
- A refresh cut by a pause of the process (a serverless freeze: the process did not run for more than 500 ms while it waited) is not a failure: no wait, no warning, and the next block tries again. A busy process gives the same signal, so this counts only when there is a copy and once in a row (a good download resets it). A first download, or the second pause in a row, is a failure.
- One warning per prompt name and cause, through the logger of the SDK; it never holds the key. A cause is: not configured, no answer (refused, host not found, TLS error, timed out), each HTTP status, or a body that is not valid. The text of the warning has the detail.

**Which version.** It is chosen when the block starts and does not change inside it. Every SDK MUST compute the same one:

1. The key is the `key` argument, else the id of the enclosing conversation (the process-local mark, else the incoming baggage), else a random value for this block.
2. `n` is the first 4 bytes, big endian, of SHA-256 of the UTF-8 bytes of `seed + ":" + key`, as an unsigned integer. Text that is not valid Unicode is hashed with U+FFFD in the place of each lone surrogate.
3. The bucket is `n mod 100`.
4. Walk the variants in ascending version, adding weights. The first one whose running sum is greater than the bucket is the version.

**Text.** A variable is `{{name}}`, with `name` = `[A-Za-z_][A-Za-z0-9_]*` and optional spaces or tabs inside the braces. Any other brace text stays as it is. Rendering is one pass: a value that holds `{{x}}` is not expanded. A missing variable is an error that names it; an extra argument is ignored. A value MUST be text; another type is an error that names the variable.

**Marks.** Every span that starts inside the block has `ctxflow.prompt.name` (string) and `ctxflow.prompt.version` (int); with the fallback, only the name. The identity processor copies them (section 4.2). The inner block wins as a whole, and the marks of the outer open block are back after it, also after an exception. They are local to the process and never go in the baggage. The block opens no span and does not mark the span that is active when it starts. The text of the prompt never goes in a `ctxflow.*` attribute.

**The end of a block** never raises an error of its own and never hides an exception of the application, also when it runs in another context than its start (a generator of a streamed response, an async generator closed from another task).

- It takes the mark from the context the block ran in, not from the copies made before. So work that starts inside the block keeps its mark after the block has ended, as with `conversation()`: a task, a thread that carries the context, a call still running. When a block ends in another context than it started in, it ends for all of them.
- Blocks of one context can end in another order than they started (two generators read in turns). While a block is open, a span has the marks of the innermost open one; when all have ended no mark is left. The end of a `prompt()` block changes no mark of `conversation()` or `pipeline()`, and the end of one of those does not remove the mark of an open `prompt()` block.
- One exception: when a current span (`start_as_current_span`), a `conversation()` or a `pipeline()` ends out of order in one context (two generators read in turns, one of them without a `prompt()`), an old OpenTelemetry context can come back. Its ended span, conversation or pipeline is then current again, and the mark of an ended `prompt()` block can come back with it, also over a block that is still open.

**An attached context** brings its marks with it (a worker that takes the context of a job): they win over the marks of a block that the worker started inside, also when the context of the job is older. A context without a mark brings none, so the span keeps the mark of the block around the worker. A context captured inside a block and attached after it has ended still brings its marks, also in the same thread (a synchronous queue, a task created later). The exception is a block that ended out of order (another block, also of `conversation()` or `pipeline()`, was still open over it): the execution context where it ended, and the tasks created from it later, do not get that mark again.

**One `prompt()` per block.** One object for blocks that overlap is not supported: the end of one may take the mark of another. It raises no error and keeps no block.

**Python.** A new thread carries the context only when threading is instrumented (`opentelemetry-instrumentation-threading`); `asyncio` tasks and `asyncio.to_thread` always do. A generator runs in the context of the code that reads it: one that is first read after the block ended has no mark from it, so open the block inside the generator.

**Node.js** differs in shape. `prompt(name, fn)` or `prompt(name, { key, fallback }, fn)` runs `fn(p)` and returns a promise of its result; a bad argument rejects with a `TypeError`, and no copy with no fallback rejects with an `Error`. `p.render({ name: value })` takes one object: a missing variable is an `Error`, a value that is not a string a `TypeError`. A warning goes to `diag.warn` (`init()` sets a diagnostics logger when the application has none). The marks follow the async context, as those of `conversation()`; the body of a generator runs with the marks of the code that reads it, so read it inside `fn` to mark its spans. There is no fork to handle; each worker thread has its own copies. A pause is seen when the 2 seconds run out late (a freeze, a busy event loop). If no address of the server answers the connection, a refresh in progress can delay the end of the process, 2 seconds at most.

**PHP.** `prompt(callable $block, string $name, ?string $key = null, ?string $fallback = null, ?CacheInterface $cache = null)` runs `$block(Prompt $prompt)`; `Prompt::start()` and `end()` are the same without a closure. `render()` takes named arguments. A PHP process often lives for one request and has no threads, so:

- The copy is also kept in the PSR-16 cache the app passes (to the call, or once with `Ctxflow::setPromptCache()`) for 30 days after its last write, under a key that depends on the endpoint and the API key and holds neither in clear. A failed download is remembered there too. A cache that throws or returns something else counts as no copy.
- In PHP-FPM an old copy is served at once and refreshed in a shutdown function, after `fastcgi_finish_request()`, within 2 seconds for all the prompts of the request; an open native session is closed first, so that the next request of the user does not wait. The prompts are refreshed in the order of their last try, the oldest first; one that there is no time for keeps its copy and is tried by a later request.
- In any other SAPI (CLI, Octane, FrankenPHP, RoadRunner, Swoole) the block that finds the old copy refreshes it in line, within 1 second.
- PSR-16 has no lock: the process that refreshes first writes the time of the next try in the cache, and the few that read before that write refresh too. Processes with no copy each make their own first download.
- The download goes over a PHP stream, not the HTTP client of the exporter, so that no auto-instrumentation traces it and the time limit covers the whole answer. The name lookup of the system is outside that limit. It honours `HTTPS_PROXY`, `NO_PROXY` and, on the command line, `HTTP_PROXY`, and the OTLP TLS files. The proxy has to be an `http://` one: with an `https://` or `socks5://` proxy the download fails with the cause "proxy scheme not supported".
- A pause is also a connection error that comes just after a gap of more than 500 ms. The count of forgiven pauses is kept with the copy in the cache.
- A block that ends out of order (before a block or a scope that was opened after it) takes its mark out of the contexts opened after it, also the ones that work started inside the block still holds: its later spans have the mark of the block around, or none. After an end in order, that work keeps the mark.

## 5. Export

The SDK offers three levels of integration. A language offers the ones that fit it; all share one code path.

| Level | What the user writes | What the SDK does |
|---|---|---|
| Auto-instrumentation | Nothing in code (`ctxflow-instrument python app.py`) | A distro and configurator install the provider and the processors |
| `init()` | One line | Installs the tracer provider (idempotent, returns the provider) |
| `attach(provider)` | One line, for a provider the app owns | Adds the processors and an exporter to that provider (idempotent per provider) |

What `init()` installs when it creates the provider, in this order: the identity processor; a batch span processor over an OTLP/HTTP protobuf exporter that reads the `OTEL_EXPORTER_OTLP_*` variables. Rules:

- `init()` called again returns the first provider. A different config in the second call is ignored, with a warning.
- If the global provider is already an SDK provider, the SDK adds its processors to it instead of replacing it, and warns (Python). If it is another kind of provider, `init()` fails.
- A language whose provider takes no processors after it is built (JavaScript, PHP) cannot attach. The rule: `init()` fails with an error that says so and names the fix (call `init()` first, or put the identity processor first in your own provider), and the zero-code entry logs one warning and lets the app run without ctxflow. The rule for every SDK (the reference, `ctxflow-instrument`, logs the error and runs the app): the zero-code entry never stops the app. Any failure is one warning and ctxflow installs nothing; `init()` throws. In PHP the provider is the one in the OpenTelemetry global context: `init()` throws `RuntimeException` when a global tracer provider that is not a no-op exists (also one the app installed), and the app calls it outside any active scope, because the provider is registered in the current context. The zero-code entry sees only a provider that exists when the autoloader runs; in the usual order (autoloader first, the app provider after) it cannot warn, and a later `init()` throws.
- `attach(provider)` leaves the other exporters of the provider as they are; they see the raw spans. It adds its processors after the ones the provider already has, so the identity attributes are set after those processors ran: they do not see the identity. The same holds for `init()` over an existing SDK provider.
- Spans are batched. Export errors are logged by the exporter, never thrown to the app (a `401` from a wrong key shows in the log only).

### 5.1 Topologies

The same SDK serves two topologies; only the environment changes.

| | A. SDK to collector to core | B. SDK to core |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://<collector>:4318` | The core URL |
| `OTEL_EXPORTER_OTLP_HEADERS` | `Authorization=Bearer%20<collector token>` | `Authorization=Bearer%20<api key>` |
| API key in | the collector | every app that exports |

The SDK adds `/v1/traces` to the endpoint as every OTLP exporter does. The transport is OTLP/HTTP with protobuf bodies. gRPC and JSON bodies are not required.

### 5.2 Data

The SDK exports what the app and the instrumentation produced. It does not drop, hash, mask or sign content. If data must not leave the network, the user runs ctxflow self-hosted; there is no SDK switch for it.

## 6. Conformance

An SDK is conformant when it passes:

1. **Vectors (tier 1).** The JSON files in `packages/semconv/src/ctxflow_semconv/conformance/`, language-neutral and generated from the Python reference (`tools/vectors_gen.py`, run by `make gen`; `make gen-check` fails when a file is stale):

   | File | Cases | SDK part |
   |---|---|---|
   | `config.json` | Environment to config, or the variable that is invalid; `otel_env_defaults` | Config, exporter defaults |
   | `identity.json` | Baggage to span attributes and warnings; `conversation()` arguments to baggage or error; `pipeline()` arguments (`propagate` true, and the default) and outer baggage to baggage or error | Identity processor, `conversation()`, `pipeline()` |
   | `data-read.json` | `data_read()` arguments to the C7 attributes of a record read | `data_read` |
   | `data-write.json` | `data_write()` arguments to the C7 attributes of a record write | `data_write` |
   | `data-operation.json` | `data_operation()` argument to the C7 attribute of a declared operation | `data_operation` |
   | `source-modified-at.json` | A value to the `ctxflow.source_modified_at` attribute, and whether it logs a warning | `source_modified_at_attributes`, `sourceModifiedAtAttributes` |
   | `plain-value.json` | A value of a step to its id and basis, or the error; `artifact()` arguments to the artifact or the error | `plain_value_id`, `artifact` |
   | `step.json` | `step_attributes()` arguments to the C8 attributes of a step, or the invalid argument | `step_attributes`, `pipeline(step=...)` |
   | `text-hash.json`, `source-hash.json`, `chunk-id.json` | Hashes and ids | Ingestion extras, collector |
   | `as-id.json`, `chunk-text-hashes.json` | A chunk id field to the id; chunk texts to their text hashes | Hash helpers (`as_id`, `chunk_text_hashes`) |

   `prompt()` (section 4.11) has `prompt.json` (assignment, text, arguments and download answers; its expected values do not come from an SDK) and the behaviour cases `conformance/prompt/behaviour.json`. Both are played by `conformance/prompt_harness.py` with a driver of each language (its docstring has the format).

   JSON readers MUST decode integers beyond 2^53 without loss (the integers of `plain-value.json` and `step.json`): JavaScript with a `BigInt` reviver or the source text, PHP with `JSON_BIGINT_AS_STRING`. A case of `plain-value.json` marked `beyond_int64` has an integer that a PHP `int` cannot hold: PHP skips it. Cases marked `int64_only` are the ones an SDK without int64 attributes drops (section 4.2). The `notes` of each file say what is not obvious.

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
    <name>.golden.json          its golden: the normalized output of the Python driver, profile `full`
    <name>.common.golden.json   the same run in profile `common` (section 7.4), the reference of the SDKs that are not Python
  drivers/<language>/
    driver.json                 how to run the driver
    ...                         the driver itself
```

`make gen` rewrites every golden with the Python driver (`python conformance/harness.py gen`). `make gen-check` plays every scenario again and fails, naming the file, when a committed golden differs or when a golden has no scenario. `python conformance/harness.py compare <driver> [scenario ...]` plays the scenarios (all by default) with `conformance/drivers/<driver>`, normalizes the output in the profile of its `driver.json` and compares it with the golden of that profile (`full`: `<name>.golden.json`; `common`: `<name>.common.golden.json`). It prints a unified diff and exits with 1 on any difference, and prints `ok` per scenario otherwise. This is the check of the other SDKs (and the tier 3 job).

A golden changes only for a reason in the behaviour of the Python SDK, never to make another SDK pass.

### 7.2 Scenario

A UTF-8 JSON file that follows `schema.json`. Top level: `name` (the file name without `.json`), `description`, `env` and `steps` (at least one step, and the scenario MUST export at least one span), and optionally `drivers` and `stub` (below). The `turn` of a `conversation` step is at most 2^53 - 1 in a scenario (section 4.2).

`env` maps variable names to strings. Only `CTXFLOW_*` and `OTEL_*` names are allowed, and not `OTEL_EXPORTER_OTLP_ENDPOINT` (the harness sets it).

`steps` is a list of steps, played in order. Each step is an object with an `op`:

| `op` | Fields | What the driver does |
|---|---|---|
| `conversation` | `id` (string), `end_user_id`, `title` (strings, optional), `propagate` (boolean, optional), `turn` (agent name, optional), `input`, `output`, `error` (optional), `steps` | Runs the child steps inside `conversation(id, end_user_id, title, propagate, turn)` (section 4.3): without `turn` no span of its own; the spans of the child steps carry its marks. A field that is absent is not passed. With `turn` the block also opens the turn span `invoke_agent <turn>` and gets the turn: `input` and `output` are set on it as in `agent_turn`. With `error` the block ends with an exception with that message (after the child steps and the output), which the driver swallows; with `turn` it is recorded on the turn span. |
| `span` | `name`, `attributes` (object, optional), `source_modified_at` (any JSON value, optional), `steps` (optional) | Starts a span (kind INTERNAL) with these attributes, makes it the current span while the child steps run, ends it after them. With `source_modified_at` it also starts with the attributes that `source_modified_at_attributes(value)` (JavaScript and PHP `sourceModifiedAtAttributes`) returns for it. |
| `source_modified_at` | `value` (string or `null`), `steps` | Runs the child steps inside the source-time block of the SDK (Python `source_modified_at(value)`, JavaScript and PHP `sourceModifiedAt(value, fn)`). No span of its own. |
| `retrieval` | `name` (default `retrieve`), `query` (optional), `documents`: list of `{id, text, score?}` | A span that is a leaf: attributes `openinference.span.kind` = `RETRIEVER`, `input.value` = `query`, and for the document at index `i` (from 0) `retrieval.documents.<i>.document.id`, `.document.content` and, if `score` is there, `.document.score` (a double). |
| `llm` | `name` (default `generate`), `model`, `prompt` (optional), `output` | A leaf span: `openinference.span.kind` = `LLM`, `llm.model_name` = `model` (optional), `input.value` = `prompt` (optional), `llm.output_messages.0.message.role` = `assistant` and `llm.output_messages.0.message.content` = `output`. An absent optional field gives no attribute. |
| `agent_turn` | `agent`, `steps`, `input` (optional), `output` (optional) | Runs the child steps inside the agent-turn helper of the SDK (Python `agent_turn`, JavaScript `agentTurn`, PHP `agentTurn`): a span `invoke_agent <agent>` with `gen_ai.operation.name` and `gen_ai.agent.name`, current while they run. `input` and `output` are set with the turn object of the helper (Python `set_input`/`set_output`, JavaScript `setInput`/`setOutput`, PHP `setInput`/`setOutput`): `input.value` before the child steps, `output.value` after them. |
| `tool` | `name`, `call_id` (optional), `async` (optional), `error` (optional), `steps` (optional) | Runs the child steps inside the tool-call helper of the SDK (Python `tool`, JavaScript `tool`, PHP `tool`): a span `execute_tool <name>` with `ctxflow.tool.kind`, `ctxflow.tool.name` and, if given, `ctxflow.tool.call_id`, current while they run. With `error` the call ends with an exception with that message (after the child steps), which the driver swallows. With `async` the driver plays the `async with` form in Python; the other drivers have one form. |
| `openai_chat` | `api` (`chat`, default, or `responses`), `model`, `system` (optional), `prompt`, `expect_error` (optional) | A call with the real `openai-php/client`, built by the SDK instrumentation, to the stub of the scenario: `chat()->create()` or `responses()->create()` with the messages `system` and `prompt`. The span is made by the instrumentation, not by the driver. With `expect_error` the call MUST throw an exception of the library, which the driver swallows. Only for a scenario with `drivers` and `stub`. |
| `llphant_chat` | `provider` (`openai`, default, `mistral`, `gemini`, `anthropic` or `ollama`), `model`, `system` (optional), `prompt`, `tools` (optional list of `{name, description, parameters: [{name, type, description}], result}`), `expect_error` (optional) | A call with the real LLPhant chat of the provider (`OpenAIChat`, `MistralAIChat`, `GeminiAIChat`, `AnthropicChat`, `OllamaChat`), built by the SDK instrumentation, to the stub of the scenario (`stub.<provider>`, `stub.openai` by default): `generateText(prompt)`. LLPhant runs the tool calls of the answer itself (a tool answers with its canned `result`); the stub answers a request whose last message is a tool result with `<model>+tool_result` when it exists, and a request that is the target of a redirect (`?redirected=1`) with `<model>+redirected`. The spans (a chat per request, an `execute_tool` per tool call) are made by the instrumentation. With `expect_error` the call MUST throw the HTTP exception of the library (LLPhant's `HttpException`, or Guzzle's for Ollama). The `error.type` of a failed call is the provider error code (else its type, else the HTTP status), and a non-2xx answer is an ERROR span, a 3xx too. Only for a scenario with `drivers` and `stub`. |
| `llphant_embed` | `provider` (`openai`, `mistral` or `ollama`), `model`, `input` | One `embedText(input)` of the real LLPhant embedding generator of the provider, built by the SDK instrumentation, against the stub (`stub.<provider>[model]`). The span (`embeddings <model>`, with the model and the input tokens the provider reports) is made by the instrumentation; the vectors and the texts are not on it. Only for a scenario with `drivers` and `stub`. |
| `prism_text` | `structured`, `with_tool` (optional booleans), `model`, `system` (optional), `prompt`, `expect_error` (optional) | A call with the real Laravel Prism (`Prism::text()`, or `Prism::structured()`) built by the SDK instrumentation, to the OpenAI stub of the scenario; with `with_tool` the call has a tool and Prism may loop. The spans are made by the instrumentation. With `expect_error` the call MUST throw a Prism exception. Only for a scenario with `drivers` and `stub`. |
| `neuron_agent` | `agent` (optional), `model`, `system` (optional), `prompt`, `tool` (optional `{name, description, result}`), `expect_error` (optional) | One run of a real Neuron AI agent against the OpenAI stub of the scenario. The spans (`invoke_agent`, `chat`, `execute_tool`) are made by the instrumentation. With `expect_error` the run MUST fail with the HTTP exception of the library. Only for a scenario with `drivers` and `stub`. |
| `selection` | `name`, `reason`, `source`, `block`, `error` (optional), `items`: list of `{id, text?, score?, metadata?, pair?}`, `keep`: positions in `items`, or plain strings | Runs the selection helper of the SDK (section 4.10) over `items`; an item with `pair` is passed as the two entry list (Python: a tuple) of the item without `pair` and that number. A position in `keep` is the item at that position, the same object; a string in `keep` is passed as that plain string. Without `block` the helper wraps a function that receives `items` and returns the kept ones; with `block` it is the block form (Python `with selection(..., items=)`, JavaScript and PHP `selectionSpan`), which calls `keep()`. With `error` the code of the step ends with an exception with that message (in the block form after `keep()`), which the driver swallows. |
| `step` | `name`, `inputs`, `outputs`, `attempt`, `propagate`, `async`, `error` (as in `pipeline`), `steps` (optional) | Runs `step(name, inputs, attempt, propagate)` of the SDK (section 4.8): inside a `pipeline` step it is the step of that pipeline, outside any pipeline it has no `ctxflow.pipeline.*` key. The children, the outputs and the error are as in `pipeline`. |
| `pipeline` | `id`, `name`, `parent`, `step`, `inputs`, `outputs` (optional lists of `{value, derived_from?}`), `attempt`, `propagate`, `async`, `error` (optional), `steps` (optional) | Runs `pipeline(id, name, parent, step, inputs, attempt, propagate)` of the SDK (section 4.8). A field that is absent is not passed. Inside it: the child steps, then the outputs (each with the inputs it derives from; absent: every input), then, if `error` is given, an exception with that message. The driver swallows it after the step span ended, which MUST end with the status ERROR and the outputs written (a block without `step` has no span). With `async` the driver plays the async form of its language (Python `async with`, JavaScript a block that awaits); PHP has none and plays a normal block. A value is a string, an integer, `{"bytes_hex": ...}` or `{"artifact": {kind, id, hash?}}`. |

`drivers` (optional) lists the drivers that play the scenario; without it every driver plays it. A scenario that needs a library of one language (tier 2 of the instrumentations) names its driver, for example `["php"]`: the other drivers, the Python one included, skip it (`compare` prints `skip`), `make gen` writes no golden for it, and `make gen-check` accepts the golden of the named driver profile (`<name>.common.golden.json` for PHP), which is written by hand from the GenAI attributes (OpenTelemetry GenAI semantic conventions: `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`/`output_tokens`, `gen_ai.input.messages`, `gen_ai.output.messages`, `error.type`), not generated. `stub.openai` maps a request `model` to the `status` and `body` that the local stub of the OpenAI API answers; the driver starts that stub, no mock of an internal module is involved.

A `span` attribute value is a string, an integer, a double, a boolean or an array of one of these. The type comes from the JSON value, and a driver cannot rely on the text `1.0` (JavaScript reads it as the integer 1 and OpenTelemetry JS exports it as `intValue`): a number with an integral value is an integer, and a double MUST have a fraction (`0.5`, not `1.0`). The schema enforces this for `score`; the attribute value `1.0` is simply the integer 1. A `retrieval` or `llm` step is a span made with the attributes above and nothing else: the driver does not call an LLM library. Spans started by a step are children of the span that is current when the step runs, so nesting follows the nesting of the steps. The driver makes spans with a tracer named `ctxflow-conformance`, except a `span` step whose name starts with `ingest.`, which is made as the ingestion extras of the reference make it: JavaScript and PHP use a tracer named `ctxflow_otel.ingest`; Python uses `ingest_span(name)`, which also sets `ctxflow.ingest.operation`, so the scenario gives that attribute.

### 7.3 Driver

A driver is a program in `conformance/drivers/<language>/` described by `driver.json`:

```json
{ "command": ["{python}", "run.py"], "distro": "ctxflow-otel", "profile": "full" }
```

- `command`: the program and its arguments. The harness appends the absolute path of the scenario as the last argument and runs the command with the driver directory as the working directory. The token `{python}` is the interpreter of the harness.
- `distro`: the `telemetry.distro.name` the SDK emits (Python: `ctxflow-otel`). The harness fails the run when the resource has another value or none, and writes the placeholder `<distro>` in its place, so goldens are the same for every SDK.
- `scope`: the name of the instrumentation scope that the SDK uses for the spans it makes itself (the `conversation`, `pipeline` and `step` spans). It is language specific (Python `ctxflow_otel`, JavaScript `@ctxflow/otel`, PHP `ctxflow/otel`); the harness writes it as `ctxflow/otel` (section 7.4). Optional: without it nothing is renamed.
- `profile`: the normalization profile (section 7.4) the output of this driver is compared in: `full` for the reference (Python), `common` for an SDK that does not do what section 1 marks as Python only.

What the harness does for one run: it starts the stub on a free `127.0.0.1` port; it builds the environment of the driver as the environment of the harness without every variable whose name starts with `CTXFLOW_` or `OTEL_` and without the proxy variables (`http_proxy`, `https_proxy`, `all_proxy`, any case), sets `NO_PROXY` and `no_proxy` to `127.0.0.1,localhost`, then adds the scenario `env`, then sets `OTEL_EXPORTER_OTLP_ENDPOINT` to the stub (`http://127.0.0.1:<port>`, without `/v1/traces`); it runs the driver (60 s limit); it normalizes the spans the stub received. A driver that exits with a code other than 0 fails the run and its standard error is shown. A run in which the stub received no span fails too (an exporter that cannot reach the stub is an error, not an empty golden).

What the driver does:

1. Reads the scenario file. It does not set environment variables: it runs with the one it was given, so the SDK reads it like in production (section 2).
2. Calls the SDK start-up as a user does (`init()` or the zero-code entry), with no arguments. It MUST NOT add exporters, processors, resource detectors (host, process) or resource attributes of its own.
3. Plays the steps. Before it starts each span it waits 2 ms, so that the start times of spans are distinct even on a clock of 1 ms and the order of section 7.4 does not depend on the clock of the language.
4. Ends all spans, flushes and shuts the provider down (so that the batch of spans is exported), then exits with 0. It MUST NOT export more than the spans of the steps and the spans the SDK makes itself.

The stub accepts `POST /v1/traces` with an OTLP protobuf body (`Content-Type: application/x-protobuf`), plain or `gzip`/`deflate`, with a `Content-Length` or `Transfer-Encoding: chunked` (OpenTelemetry JS sends chunked bodies; a body with neither is refused); it answers 200 with an empty `ExportTraceServiceResponse`. Any other path, content type or encoding is an error response, so a driver that exports JSON or to the wrong path fails visibly. It keeps every request; the order of requests does not matter.

Standalone: `python conformance/harness.py run conformance/scenarios/rag-turn.json --driver python [--profile common] [--out file]` runs one scenario and prints (or writes) the normalized JSON.

### 7.4 Normalization

The output is the OTLP/JSON `ExportTraceServiceRequest` (protobuf JSON mapping; field names in lowerCamelCase, 64-bit integers as decimal strings, enums as numbers) of all requests merged, with these rules, applied in this order:

1. **Resource.** Requests are merged by identical resource. Dropped from the resource attributes: every `telemetry.sdk.*`, `telemetry.distro.version` (it changes with each release) and `service.instance.id` (random). `ctxflow.semconv.version` stays. `telemetry.distro.name` stays, but its value is checked against `distro` of `driver.json` and written as `<distro>`.
2. **Scope.** Only the scope `name` is kept (no version, no attributes). A scope with the `scope` name of `driver.json` is written as `ctxflow/otel`, so the spans that every SDK makes itself are in the same scope in every golden. Scopes of a resource are sorted by name. A scope with no span left (see 3) is removed, and so is a resource with no scope.
3. **Profile `common`** drops the attributes `ctxflow.retrieval.item_ids`, `ctxflow.retrieval.item_hashes` and `ctxflow.retrieval.item_verifiable` (section 1: Python only), except on the spans of a selection step (those with `ctxflow.selection.name`), where every SDK writes them (section 4.10). `full` drops nothing.
4. **Span order.** Within a scope, structural: a parent comes before its children (depth first), and siblings (and the spans whose parent is in another scope or absent) are ordered by start time, then name. The start times are used only for this, then dropped; because drivers wait 2 ms between spans (section 7.3) the order is the same on a clock of 1 ms.
5. **Time and noise.** Dropped everywhere: `startTimeUnixNano`, `endTimeUnixNano`, event `timeUnixNano`, every `dropped*Count`, `flags` and `traceState`. An event named `exception` keeps only the attribute `exception.message`: `exception.type`, `exception.stacktrace` and `exception.escaped` depend on the language.
6. **Ids.** Walking `resourceSpans`, `scopeSpans` and `spans` in the order of the output (after 1 to 4): each span's `traceId` is replaced by the order of first appearance as 32 lowercase hex digits (`00000000000000000000000000000001`, `...02`), and each `spanId` by its position as 16 hex digits (`0000000000000001`, `...02`). `parentSpanId` and the `traceId` and `spanId` of links are mapped with the same tables (an id that is not the id of an exported span gets the next number when first seen); a span with no parent has `"parentSpanId": ""`.
7. **Attributes** of every span, event and link are sorted by key (byte order of the UTF-8 key). Values keep their OTLP type: `intValue` and `doubleValue` are different, arrays keep their order.
8. **Fields.** A span has, in this order: `traceId`, `spanId`, `parentSpanId`, `name`, `kind` (number), `attributes`, `events`, `links`, `status` (the last three only when there is something to say; `status` is absent for UNSET).
9. **Text.** The reference writes it with two spaces of indent, no ASCII escaping, a final newline (`json.dumps(indent=2, ensure_ascii=False)`). The comparison between drivers is of the decoded JSON; only `make gen-check` compares text.

Two runs of one driver give identical output. The output of the `full` profile is the golden `<name>.golden.json`; the `common` one is `<name>.common.golden.json`. Anything the driver or the SDK adds that is not in the golden is a difference, including a new resource attribute or span. A new attribute of the Python SDK therefore needs a new golden (`make gen`) and a new look at the other drivers.

### 7.5 Scenarios

| Scenario | Checks |
|---|---|
| `rag-turn` | A turn with a retrieval of three documents and an LLM answer; text attributes |
| `conversation` | Scopes mark the spans inside and open none: no identity outside, the same id in an inner scope keeps the outer end user and title, another id keeps neither, identity gone after; by default the marks stay out of the baggage, and a default scope nested in a `propagate` true one does not inherit the outer keys, also nested true, default, true; two turns in a scope are two traces with the same conversation id, a turn inside an outer span is its child |
| `active-span-marks` | `conversation()` and `pipeline()` without a step also mark the active span: a span marked by each, a pipeline that fails before its first step (the span has the run id, ERROR and the `exception` event), first mark wins (a child pipeline inside a step leaves the step with the outer id, a second conversation under the same span leaves the first), and the two kinds on one span |
| `identity` | Both identity keys (`ctxflow.conversation.id` and `ctxflow.end_user.id`), a non-ASCII user id, children inherit |
| `pipeline` | `pipeline()` with and without `step` (a pipeline without a step opens no span, so its steps are separate traces that share the pipeline id), and the default `propagate`: a step with its own pipeline id, an OCR step that fails and is retried (attempt 1 and 2, bytes as an input, the outputs declared before the failure are written), a split 1 to 3, a merge 3 to 1, an embedding in pairs in the async form, a child pipeline whose spans have the outer pipeline as their parent, a step inside a step, and a default pipeline nested in one with `propagate` true (its children carry its own keys and none of the outer pipeline, a `data_write` inside carries the local mark), also nested true, default, true |
| `resource` | `telemetry.distro.name` wins over `OTEL_RESOURCE_ATTRIBUTES`; service name and other attributes are the user's |
| `tool-call` | `tool()`: a tool with a call id and a span inside it, one without a call id, one in the async form, and one that fails (ERROR status, the message, `error.type`); the status of a tool that succeeds is unset |
| `selection` | `selection` steps after a retrieval: a wrapped one that keeps some documents, a block one with a reason that keeps fewer, one that keeps nothing, one whose code throws after `keep()`, and one over the records of a data source; scores, source metadata, and texts that only leave as hashes |
| `selection-texts` | `selection` steps that pass on plain strings that are texts: the text of a received item is that item (its id and hash), another text has only its hash, and no text is an id |
| `selection-pairs` | `selection` steps over `[item, score]` entries: ids, hashes, scores and metadata of what was received and kept stay parallel, also in another order |
| `openai-php-chat` | PHP only. The real `openai-php/client` against a local stub: a chat completion, a Responses API call and a call refused with HTTP 429, each with its GenAI span under an `invoke_agent` span |
| `llphant-chat` | PHP only. The real LLPhant `OpenAIChat` against a local stub: a chat whose model calls a tool (two chat spans and an `execute_tool` span) and a call refused with HTTP 429, under an `invoke_agent` span |
| `llphant-providers` | PHP only. The real LLPhant chats of Anthropic (with a tool call and a 429), Mistral, Gemini and Ollama (with a 404 and a redirect that is followed), an OpenAI chat refused with a 302, and the embedding generators of OpenAI, Mistral and Ollama, against local stubs, under an `invoke_agent` span |

### 7.6 Replaying a golden (for the core)

A golden keeps the OTLP/JSON structure, so the core turns it back into an OTLP request by sending it as `POST /v1/traces` with `Content-Type: application/json`, after two changes:

1. **Ids.** The goldens share the same ids (`...01` is the first trace of every file). A replayer MUST replace every `traceId` and `spanId` (also `parentSpanId` and the ids in `links`) by fresh random ones, the same value for the same golden id, on every replay, so two replays or two goldens never collide.
2. **Times.** The goldens have none. A replayer adds them from the tree that `parentSpanId` defines, with a counter `t` that starts at 0 and a fixed instant `T0`: walk the spans depth first, the children of a span in file order; on entering a span set `startTimeUnixNano = T0 + t ms` and add 1 to `t`; on leaving it (after its children) set `endTimeUnixNano = T0 + t ms` and add 1 to `t`. Times are decimal strings. A parent so encloses its children, and siblings do not overlap: a later sibling starts and ends later, so the span with the latest end among the siblings is the last in file order, as in the run that made the golden.

The `ctxflow.retrieval.item_*` attributes may stay or go: the core does not need them. The golden of `rag-turn` has no `ctxflow.usage` span: the Python SDK stopped emitting it in 0.2.2, and the core ignores it from older SDKs. The resource carries `<distro>` as `telemetry.distro.name`; a replayer MAY keep it.
