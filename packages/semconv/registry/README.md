# ctxflow semantic conventions registry

Single source of truth for the contracts C1-C7 and the dialect maps. `tools/semconv_gen.py` reads every `*.yaml` here and `dialects/*.yaml` and
writes the Python constants, the JSON Schema and the TS constants. Run `make gen` after a change.

Every file has the same optional sections:

| Section | Entry | Generates |
|---|---|---|
| `attributes` | `name`, `key`, `type`, `brief`, optional `enum`, `external`, `ids`, `marker`, `content_hash`, `hash_source` | constant + JSON Schema property |
| `templates` | same as `attributes`; `key` has an `{i}` placeholder | constant + JSON Schema pattern |
| `values` | `name`, `value`, `brief` | constant (attribute values, header names, seeds) |
| `spans` | `name`, `value`, `brief` | constant (span names; `{name}` placeholder allowed) |
| `enums` | `name`, `brief`, `members` (`name`, `value`, `brief`) | `StrEnum` / TS `as const` object |

- `type`: `string`, `int`, `double`, `bool`, `string[]`, `double[]`.
- `ids: true`: the attribute holds chunk ids (generated `CTXFLOW_ID_KEYS` / `ctxflowIdKeys`); `marker: true`: a custody marker; `content_hash: true`: a hash of text or document bytes (`CONTENT_HASH_KEYS` / `contentHashKeys`). None of the `ids` or `marker` keys is allowed in document metadata. `hash_source` (with `content_hash`) lists the keys whose text the hash is of, when on the same span (generated `CONTENT_HASH_SOURCES` / `contentHashSources`). The custody collector pseudonymizes `ids` keys and keeps `content_hash` values only when they carry the key id of its key (`k:<key id>:...`); otherwise it recomputes them from their source text or drops them.
- `external`: the convention that owns the key (`openinference`, `otel-genai`, `n8n`). Keys without
  it use the `ctxflow.` prefix (ADR-012).
- `name` is the constant name in Python and TS. Keep the names of the spike's `contracts.py`.
- No attribute here carries content (P1). Content attributes of other conventions live in
  `dialects/`.

## Adapter schema (deprecated)

Deprecated (ADR-013): the observers and the signed adapters were retired with the edge worker. The schema, the `ctxflow.observe.*` attributes and the `index.change` / `source.version` spans stay in the registry, marked deprecated, so that data from pre-release builds can be read; nothing in this repository produces them any more. The rest of this section describes them as they were.

`schema/adapter.yaml` is a JSON Schema (draft 2020-12, written as YAML) of the declarative adapter an observer reads (`kind: index` or `kind: source`). It is not a registry section: `tools/semconv_gen.py` turns it into `ctxflow_semconv/schema/adapter.schema.json` (`adapter_schema()`), adds `$id`, and fails if a C1 key it lists is not a registered attribute. The digest of an adapter (`config_version` = `<name>@<version>+<digest>`) is the first 16 hex chars of the sha256 of the adapter document canonicalized with RFC 8785 (JCS). The schema carries names only, never credentials or code. The worker reads the adapter's `view`, which the customer creates from `observe index --print-view` (id, version and one text column per mapped C1 key; at N2 also `text_hash`, `sha256(text_column)` as 64 lowercase hex computed by the view in the customer's database), never the base `table`. A `kind: source` adapter (`backend: dir|s3`, `level`, `connection`, optional `prefix`, `include` globs and `id_without_suffix`) names a connection; the worker maps it to a directory or bucket in its own environment and takes S3 credentials from the standard AWS chain, so the adapter chooses nothing outside that root and never carries a secret. C6 attributes of the `source.version` span (`ctxflow.observe.{source,etag,last_modified,size}`, `ctxflow.source_id`, `ctxflow.source_hash` at N2) are in `c6-source-state.yaml`, `c1-source.yaml` and `spans.yaml`.

## Dialects

`dialects/<name>.yaml` (`openinference`, `otel-genai`, `openllmetry`, `otel-core`) lists the attribute keys of one
convention that carry content: prompts, completions, messages, document text, tool arguments and results,
system instructions, embedded text. The SDK and the collector use it to drop or hash those keys, and the
core normalizer uses it to find them. It is not the full convention, only what carries content.

| Field | Meaning |
|---|---|
| `dialect` | Name; equal to the file name (kebab-case). |
| `version` | Pinned version of the convention that was reviewed. |
| `spec` | https URL of the spec at that version. |
| `reviewed` | Starts with an ISO date, then what was read and what was left out on purpose. |
| `content` | List of `pattern`, `brief` and optional `kind` (`drop`, the default, or `filter`). Patterns are unique in a file. |

Kinds. `drop` is content: the whole value is removed or hashed. `filter` is a user-defined JSON value
(`metadata`, `document.metadata`, ...) that can carry full text and also C1 keys: only the keys of
`FILTER_ALLOWED_KEYS` (and `FILTER_ALLOWED_KEY_PATTERNS`) survive. Those are our own `ctxflow.*` keys and the
external keys declared in a C1 file. The generator only models and emits the allow-list; applying the filter
is the work of the SDK and the collector. A key that matches both kinds is `drop`.

Pattern syntax. A pattern is dotted segments. A segment is a literal (`A-Za-z0-9_`) or `*`.

- `*` is exactly one non-empty segment, with no dots: a list index (`llm.input_messages.*.message.content`
  matches `llm.input_messages.0.message.content`) or any other single name.
- A key matches a pattern when the whole key matches it, or when the key continues the match with more
  segments (`gen_ai.input.messages` also matches `gen_ai.input.messages.0.content`, and `llm.prompts` covers
  both the flattened form and the single string-array key). This covers values that an exporter flattens.
- Matching is case-sensitive. There is no other wildcard.

Rules of the maps.

- Each map is self-contained: a consumer can load one dialect and still be complete for the producers of
  that dialect. A key that two dialects emit is repeated in both (OpenLLMetry repeats `gen_ai.input.messages`).
- Over-masking is accepted on purpose. A false negative breaks custody; a false positive costs nothing. The
  `gen_ai.prompt` prefix stays in `otel-genai` (it is deprecated, but old producers send it) and also covers
  `gen_ai.prompt.name` and `gen_ai.prompt.version`.
- No registry key may match a `drop` pattern; the generator fails if one does (a template counts with `{i}`
  as `0`). `filter` keys may be in the registry: C3 sends C1 keys in `retrieval.documents.{i}.document.metadata`.

The generator turns the patterns into regexes (`^seg\.[^.]+\.seg(?:\..+)?$`, valid in Python `re.fullmatch` and
JS `RegExp`) and writes the same data to three places, so that the semantics cannot drift:

- `_generated.py`: `DIALECTS` (frozen `Dialect` with `ContentKey(pattern, regex, kind)`),
  `FILTER_ALLOWED_KEYS`, `FILTER_ALLOWED_KEY_PATTERNS`. `ctxflow_semconv.content_kind(key)` returns
  `"drop"`, `"filter"` or `None`; `is_content_key(key)` is true for both kinds.
- `generated/ts/semconv.ts`: the same data `as const` plus `contentKind(key)` and `isContentKey(key)`.
- `schema/content-keys.json`: the same data for tools that are neither Python nor TS (the collector config).

Strictness. The generator rejects unknown fields in every entry, an `external` that is not one of
`openinference`, `otel-genai`, `openllmetry`, `n8n`, a template without exactly one `{i}`, duplicate enum member
names or values, member names that are not UPPER_SNAKE, and names that the generated files define themselves
(`Dialect`, `DIALECTS`, `SEMCONV_VERSION`, ...).

To pin a new version of a dialect: read the upstream spec of that version, update the list, `version`, `spec`
and `reviewed`, then run `make gen`.

## Custody keys

`custody.yaml` holds the resource attributes `ctxflow.custody.mode` (enum `CustodyMode`: `off`, the default since ADR-014, `on`, `collector`) and `ctxflow.custody.key_id` (the 8-hex id of the customer key the SDK runs with, absent without a key; not secret), the marker `ctxflow.custody.applied` (set by the custody collector), the deprecated `ctxflow.custody.ids`, the keyed format (`KEYED_PREFIX`: `k:<key id>:<hex>`, key id from `KEY_ID_INPUT`, ADR-014), and the two prefixes of the keys that replace a dropped content value (custody mode only):
`ctxflow.custody.hmac.<original key>` (hex HMAC-SHA256, 64 chars) and `ctxflow.custody.len.<original key>`
(length in bytes, integer >= 0). The generator emits a schema pattern per prefix that allows them
only when the original key matches a content pattern (`drop` or `filter`: a filter value that is not a JSON
object falls back to `drop`). The attribute `ctxflow.custody.len.status.description` holds the length of the removed span status description. The prefix must not be a suffix (`<key>.hmac`): a
dialect pattern also matches the keys that continue it, so a suffix key would be content again. The
generator fails if a prefix plus a key matches any content pattern.
