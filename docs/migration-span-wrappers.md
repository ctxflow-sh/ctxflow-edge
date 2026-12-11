# Migration: span wrappers and the `ctxflow.*` keys

This note covers a breaking change in the Python (`ctxflow-otel`), Node.js (`@ctxflow/otel`) and PHP (`ctxflow/otel`) SDKs. It belongs to the next release of each SDK; the release notes link here. The earlier SDK versions are unpublished, so there is no compatibility layer: the SDKs write only the `ctxflow.*` keys, and an app or a collector rule that read the old keys must read the new ones. The rules are in [the SDK specification](sdk-spec.md), sections 4.3 and 4.8.

## What changed

| Before | Now |
|---|---|
| `conversation(...)` only changed the baggage. | It opens a span `conversation` (kind INTERNAL) that carries `ctxflow.conversation.id`, `ctxflow.end_user.id` and `ctxflow.conversation.title`. The baggage is still on by default. |
| `pipeline(id, name, parent)` only changed the baggage. | It opens a span `pipeline <name>` (`pipeline` with no name) that carries `ctxflow.pipeline.id`, `ctxflow.pipeline.name` and `ctxflow.pipeline.parent_id`. The baggage is still on by default. |
| `step(name, inputs, attempt)` was a separate helper and span. | Removed, with the `Step` type. Use `pipeline(id, step=name, inputs=..., attempt=...)`: the span is `step <name>`, carries the pipeline keys and the same `ctxflow.step.*` attributes, and `.output(value, derived_from)` is on the object that `pipeline` gives to the block. |
| The parent of a nested pipeline came from the baggage. | It is `parent` if given, else the id of the enclosing `pipeline` block of the same process (a context variable), else the pipeline of incoming baggage. |
| A `pipeline` block had no mark of its own. | The span of a `pipeline` call without `step=` also carries `ctxflow.pipeline.operation` = `block`, and `ctxflow.pipeline.attempt` when you pass `attempt=` (an integer from 1; a higher attempt of the same run id replaces the earlier ones). Neither key goes in the baggage or on a child span, `ingest_span` or `data_write_span`. `attempt=` without `step=` was an error before; `inputs=` still needs a step. |
| `ingest_span` and `data_write_span` had the pipeline id only through the baggage. | Inside a `pipeline` block they also write `ctxflow.pipeline.id` themselves (`ingest_span` is Python only). |

## New option: `propagate`

`propagate` is `True` by default, so the baggage behaves as before: the identity processor copies the keys to every span started inside, and the baggage propagator sends them to other services. With `propagate=False` (`{ propagate: false }` in JavaScript, `propagate: false` in PHP) the mark is on the wrapper span only: nothing is copied to the spans inside, nothing travels, and the block does not inherit the outer mark of the same kind (a conversation block removes the conversation keys from the baggage, a pipeline block removes the pipeline keys, for the duration of the block; the outer baggage is back when it ends). Keys of the other kind stay. The conversation title never goes in the baggage in either mode. The pipeline id, name and parent stay available inside the block, from a process-local mark, to `ingest_span`, `data_write_span` (which write all three) and a nested `pipeline`, whatever `propagate` says.

## How to migrate

Python:

```python
# before
with pipeline("run-1", name="crm-sync"):
    with step("split", inputs=[doc]) as s:
        s.output(chunk, derived_from=[doc])

# after
with pipeline("run-1", name="crm-sync"):  # optional: it now adds a span
    with pipeline("run-1", step="split", inputs=[doc]) as s:  # the same id reopens the pipeline
        s.output(chunk, derived_from=[doc])
```

JavaScript:

```js
// before
await pipeline("run-1", { name: "crm-sync" }, () =>
  step("split", { inputs: [doc] }, (s) => s.output(chunk, { derivedFrom: [doc] })),
);

// after
await pipeline("run-1", { name: "crm-sync", step: "split", inputs: [doc] }, (run) =>
  run.output(chunk, { derivedFrom: [doc] }),
);
```

PHP:

```php
// before
pipeline(fn() => step(fn(Step $s) => $s->output($chunk, [$doc]), 'split', [$doc]), 'run-1', 'crm-sync');

// after
pipeline(fn(Pipeline $run) => $run->output($chunk, [$doc]), 'run-1', 'crm-sync', step: 'split', inputs: [$doc]);
```

1. Replace each `step(name, inputs, attempt)` by `pipeline(id, step=name, inputs=inputs, attempt=attempt)`. The id is required: a step belongs to a pipeline run. When the step runs inside a `pipeline` block with the same id, it reopens that pipeline and keeps its name and parent.
2. An outer `pipeline(id)` around steps is still allowed and now adds a span.
3. Code that read the span list of a trace and expected no `conversation` or `pipeline` span (for example a test that counts spans) sees one more span per wrapper.
4. Services that relied on the baggage to label their own spans need no change.
5. A job that starts a new trace marks again: open `conversation(...)` or `pipeline(...)` where the work starts.
6. `conversation()` no longer takes `turn` or `session_id` (`turn` and `sessionId` in JavaScript, `$turn` and `$sessionId` in PHP): the turn index has no key (it is the rank of the turn by start time in the conversation), and the session id was a second name of the conversation id. `user_id` is now `end_user_id` (`endUserId` in JavaScript, `$endUserId` in PHP), to match the key `ctxflow.end_user.id`. Remove those arguments.
7. The identity processor copies only the keys marked `baggage` in the registry. Baggage that carries `gen_ai.conversation.id`, `session.id`, `user.id` or `ctxflow.turn` (from an app or a service of another version) is no longer copied to the spans.

## Renamed keys

| Before | Now |
|---|---|
| `gen_ai.conversation.id`, `session.id` | `ctxflow.conversation.id` |
| `user.id` | `ctxflow.end_user.id` |
| `ctxflow.turn` | none (deprecated in the registry) |
| `gen_ai.operation.name` = `invoke_agent` (`agent_turn`) | `ctxflow.agent.operation` = `invoke` |
| `gen_ai.agent.name` (`agent_turn`) | `ctxflow.agent.name` |
| (none) `data_write_span` | adds `ctxflow.data.operation` = `write` |
| (none) `ingest_span`, ingest hooks | add `ctxflow.ingest.operation` (`run`, `parse`, `chunk`, `embed`, `upsert`, `delete`) |

Not renamed: the content keys (`input.value`, `output.value`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`) and `error.type`. They are the only keys of another convention that the wrappers and helpers write (`conversation`, `pipeline`, `agent_turn`, `data_write_span`, the ingest spans). The PHP instrumentations of libraries (LLPhant, Neuron AI, OpenAI, Prism) are not changed in this release: they still write the GenAI convention (`gen_ai.*`) for the spans of the library.
