# ctxflow semantic conventions registry

Single source of truth for the contracts C1-C7. `tools/semconv_gen.py` reads every `*.yaml` here and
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
