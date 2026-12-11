# ctxflow semantic conventions registry

Single source of truth for the contracts C1-C8. `tools/semconv_gen.py` reads every `*.yaml` here and
writes the Python constants, the JSON Schema and the TS constants. Run `make gen` after a change.

Every file has the same optional sections:

| Section | Entry | Generates |
|---|---|---|
| `attributes` | `name`, `key`, `type`, `brief`, optional `enum`, `external`, `gated`, `baggage` | constant + JSON Schema property |
| `templates` | same as `attributes`; `key` has an `{i}` placeholder | constant + JSON Schema pattern |
| `values` | `name`, `value`, `brief` | constant (attribute values, header names, seeds) |
| `spans` | `name`, `value`, `brief` | constant (span names; `{name}` placeholder allowed) |
| `enums` | `name`, `brief`, `members` (`name`, `value`, `brief`) | `StrEnum` / TS `as const` object |

- `type`: `string`, `int`, `double`, `bool`, `string[]`, `double[]`, `bool[]`, `int[]`. An `enum` goes on a `string` or a `string[]` (every item is a member).
- `external`: the convention that owns the key (`openinference`, `otel-genai`, `n8n`). Keys without
  it use the `ctxflow.` prefix (ADR-012).
- `name` is the constant name in Python and TS. Keep the existing names.
- `gated`: `true` marks a `ctxflow.*` key that is not content but that the consumer decides whether to keep (a
  readable title may name a person). It is a mark on the registry key, not a `drop` or `filter` pattern, so it
  never clashes with the rule below. The generator emits `GATED_KEYS` and `is_gated_key(key)` (Python),
  `isGatedKey(key)` (TS and PHP), `gatedKeys` in `schema/content-keys.json` and `x-ctxflow-gated` in the JSON
  Schema. It only declares the mark; applying it is up to the consumer.
- `baggage`: `true` marks a `string` or `int` key that travels in the W3C baggage and that every SDK copies from the baggage to each span at start (`ctxflow.conversation.id`, `ctxflow.end_user.id` and the `ctxflow.pipeline.*` keys). The generator emits `BAGGAGE_KEYS` (a flat list in registry order) in Python, TS and PHP, so a new baggage key needs no code in the SDKs. The conversation title is `gated`, so it is never baggage. It is not allowed on templates, on other types or on a `gated` key.
- A ctxflow pipeline (C8, `ctxflow.pipeline.*` and `ctxflow.step.*`) is not a workflow of another tool: n8n workflows (`workflow.execute`) and the GenAI `invoke_workflow` operation are other concepts, and they do not use these keys.
- The wrappers and helpers of the SDKs (`conversation`, `pipeline`, `agent_turn`, `data_write_span`, the ingest
  spans) write only `ctxflow.*` keys, with these exceptions: the content keys of a span the helpers set from
  the app (`input.value`, `output.value`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`) and
  `error.type`. A receiver reads the keys of other conventions (`gen_ai.*`, `session.id`, `user.id`) as sources
  of the ctxflow keys; the wrappers do not write them. The instrumentations of third-party libraries (for
  example the PHP ones for LLPhant, Neuron AI, OpenAI and Prism) follow the convention of the library and
  still write `gen_ai.*`.
- No `ctxflow.*` attribute here carries content (P1).

## Adapter schema (deprecated)

Deprecated (ADR-013): the observers and the signed adapters were retired with the edge worker. The schema, the `ctxflow.observe.*` attributes and the `index.change` / `source.version` spans stay in the registry, marked deprecated, so that data from pre-release builds can be read; nothing in this repository produces them any more. The rest of this section describes them as they were.

`schema/adapter.yaml` is a JSON Schema (draft 2020-12, written as YAML) of the declarative adapter an observer reads (`kind: index` or `kind: source`). It is not a registry section: `tools/semconv_gen.py` turns it into `ctxflow_semconv/schema/adapter.schema.json` (`adapter_schema()`), adds `$id`, and fails if a C1 key it lists is not a registered attribute. The digest of an adapter (`config_version` = `<name>@<version>+<digest>`) is the first 16 hex chars of the sha256 of the adapter document canonicalized with RFC 8785 (JCS). The schema carries names only, never credentials or code. The worker reads the adapter's `view`, which the customer creates from `observe index --print-view` (id, version and one text column per mapped C1 key; at N2 also `text_hash`, `sha256(text_column)` as 64 lowercase hex computed by the view in the customer's database), never the base `table`. A `kind: source` adapter (`backend: dir|s3`, `level`, `connection`, optional `prefix`, `include` globs and `id_without_suffix`) names a connection; the worker maps it to a directory or bucket in its own environment and takes S3 credentials from the standard AWS chain, so the adapter chooses nothing outside that root and never carries a secret. C6 attributes of the `source.version` span (`ctxflow.observe.{source,etag,last_modified,size}`, `ctxflow.source_id`, `ctxflow.source_hash` at N2) are in `c6-source-state.yaml`, `c1-source.yaml` and `spans.yaml`.

## Generated files

The generator writes the same data to several places, so that the semantics cannot drift:

- `_generated.py`: the constants and enums, `FILTER_ALLOWED_KEYS`, `FILTER_ALLOWED_KEY_PATTERNS`, `GATED_KEYS` and `BAGGAGE_KEYS`.
- `generated/ts/semconv.ts` and `generated/php/Semconv.php`: the same data and `isGatedKey(key)`.
- `schema/content-keys.json`: the key lists, for tools that are neither Python, TS nor PHP.

`FILTER_ALLOWED_KEYS` (and `FILTER_ALLOWED_KEY_PATTERNS`) list our own `ctxflow.*` keys and the external keys declared in a C1 file. The generator only models and emits the list; applying it is up to the consumer.

Strictness. The generator rejects unknown fields in every entry, an `external` that is not one of
`openinference`, `otel-genai`, `openllmetry`, `n8n`, a template without exactly one `{i}`, duplicate enum member
names or values, member names that are not UPPER_SNAKE, and names that the generated files define themselves
(`SEMCONV_VERSION`, `GATED_KEYS`, ...).
