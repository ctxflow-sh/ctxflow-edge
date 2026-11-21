# ctxflow semantic conventions registry

Single source of truth for the contracts C1-C7 and the dialect maps. `tools/semconv_gen.py` reads every `*.yaml` here and `dialects/*.yaml` and
writes the Python constants, the JSON Schema and the TS constants. Run `make gen` after a change.

Every file has the same optional sections:

| Section | Entry | Generates |
|---|---|---|
| `attributes` | `name`, `key`, `type`, `brief`, optional `enum`, optional `external` | constant + JSON Schema property |
| `templates` | same as `attributes`; `key` has an `{i}` placeholder | constant + JSON Schema pattern |
| `values` | `name`, `value`, `brief` | constant (attribute values, header names, seeds) |
| `spans` | `name`, `value`, `brief` | constant (span names; `{name}` placeholder allowed) |
| `enums` | `name`, `brief`, `members` (`name`, `value`, `brief`) | `StrEnum` / TS `as const` object |

- `type`: `string`, `int`, `double`, `bool`, `string[]`, `double[]`.
- `external`: the convention that owns the key (`openinference`, `otel-genai`, `n8n`). Keys without
  it use the `ctxflow.` prefix (ADR-012).
- `name` is the constant name in Python and TS. Keep the names of the spike's `contracts.py`.
- No attribute here carries content (P1). Content attributes of other conventions live in
  `dialects/`.

## Dialects

`dialects/<name>.yaml` (`openinference`, `otel-genai`, `openllmetry`) lists the attribute keys of one
convention that carry content: prompts, completions, messages, document text, tool arguments and results,
system instructions, embedded text. The SDK and the collector use it to drop or hash those keys, and the
core normalizer uses it to find them. It is not the full convention, only what carries content.

| Field | Meaning |
|---|---|
| `dialect` | Name; equal to the file name (kebab-case). |
| `version` | Pinned version of the convention that was reviewed. |
| `spec` | https URL of the spec at that version. |
| `reviewed` | Starts with an ISO date, then what was read and what was left out on purpose. |
| `content` | List of `pattern` and `brief`. Patterns are unique in a file. |

Pattern syntax. A pattern is dotted segments. A segment is a literal (`A-Z a-z 0-9 _`) or `*`.

- `*` is exactly one non-empty segment, with no dots: a list index (`llm.input_messages.*.message.content`
  matches `llm.input_messages.0.message.content`) or any other single name.
- A key matches a pattern when the whole key matches it, or when the key continues the match with more
  segments (`gen_ai.input.messages` also matches `gen_ai.input.messages.0.content`). This covers values
  that an exporter flattens.
- Matching is case-sensitive. There is no other wildcard.

The generator turns the files into `DIALECTS` (a tuple of frozen `Dialect` with `content_patterns`) in
Python, and into the `DIALECTS` `as const` object in TS. `ctxflow_semconv.is_content_key(key)` applies the
patterns of every dialect.

To pin a new version of a dialect: read the upstream spec of that version, update the list, `version`, `spec`
and `reviewed`, then run `make gen`.
