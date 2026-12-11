# Migration: span wrappers and the `ctxflow.*` keys

This note covers a breaking change in the Python (`ctxflow-otel`), Node.js (`@ctxflow/otel`) and PHP (`ctxflow/otel`) SDKs. It belongs to the next release of each SDK; the release notes link here. The change is breaking against the published 0.3.1 versions, and there is no compatibility layer: the SDKs write only the `ctxflow.*` keys, and an app or a collector rule that read the old keys must read the new ones. The rules are in [the SDK specification](sdk-spec.md), sections 4.3 and 4.8.

## What changed

| Before | Now |
|---|---|
| `conversation(...)` only changed the baggage. | It marks the spans started in its block with `ctxflow.conversation.id`, `ctxflow.end_user.id` and `ctxflow.conversation.title`. It opens no span. The baggage is off by default (see `propagate` below). |
| `pipeline(id, name, parent)` only changed the baggage. | It marks the spans started in its block with `ctxflow.pipeline.id`, `ctxflow.pipeline.name` and `ctxflow.pipeline.parent_id`. It opens no span. The baggage is off by default (see `propagate` below). |
| `step(name, inputs, attempt)` was a separate helper and span. | Removed, with the `Step` type. Use `pipeline(id, step=name, inputs=..., attempt=...)`: it opens the span `step <name>`, which carries the pipeline keys and the same `ctxflow.step.*` attributes, and `.output(value, derived_from)` is on the object that `pipeline` gives to the block. |
| The parent of a nested pipeline came from the baggage. | It is `parent` if given, else the id of the enclosing `pipeline` block of the same process (a context variable), else the pipeline of incoming baggage. |
| `ingest_span` and `data_write_span` had the pipeline id only through the baggage. | Inside a `pipeline` block they also write `ctxflow.pipeline.id` themselves (`ingest_span` is Python only). |
| A turn (`agent_turn`) and a step are spans. | They are the units of a trace. Without an active span, each starts a trace: the turns of a conversation are separate traces that share `ctxflow.conversation.id`, and the steps of a pipeline are separate traces that share `ctxflow.pipeline.id`. Inside an active span (for example an HTTP request) they are its children and stay in its trace. |

## New option: `propagate`

`propagate` is `False` by default (`{ propagate: false }` in JavaScript, `propagate: false` in PHP), so a block no longer puts anything in the baggage: the marks are kept in the process-local context only. The spans of this process started inside the block carry them and they reach the backend with the spans, but nothing travels to other services. If a service you call must see the conversation or the pipeline (for example an MCP server), pass `propagate=True`: the id and the end user (or the pipeline keys) then go in the baggage. The baggage travels in plain HTTP headers to every service the process calls, third parties too; the backend resolves the marks per trace from the spans, so downstream spans do not need them. Either way the baggage keys of the same kind around the block never leak inside (a conversation block removes the conversation keys, a pipeline block removes the pipeline keys, for the duration of the block; the outer baggage is back when it ends). A conversation block with the id of the enclosing conversation reopens it and keeps the outer title and end user unless it passes its own; with another id it inherits nothing. Keys of the other kind stay. The conversation title never goes in the baggage in either mode. The pipeline id, name and parent are also available inside the block, from the process-local mark, to `ingest_span`, `data_write_span` (which write all three) and a nested `pipeline`, whatever `propagate` says.

## How to migrate

Python:

```python
# before
with pipeline("run-1", name="crm-sync"):
    with step("split", inputs=[doc]) as s:
        s.output(chunk, derived_from=[doc])

# after
with pipeline("run-1", name="crm-sync"):  # optional: it marks the spans of the block; no span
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
2. An outer `pipeline(id)` around steps is still allowed. It opens no span: each step is a span, and without an active span it starts its own trace, with the same `ctxflow.pipeline.id`. An error raised in the block outside a step is recorded on the active span (if any) with the run id on the `exception` event, and the run counts as failed.
3. `conversation()` opens no span either. A turn inside it starts a trace when no span is active, so a trace is one turn, not one conversation: group by `ctxflow.conversation.id`. If an HTTP server span is active, the turn is its child and stays in the trace of the request.
4. Services that relied on the baggage to label their own spans need the caller to pass `propagate=True`.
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
