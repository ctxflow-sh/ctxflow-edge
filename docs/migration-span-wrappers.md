# Migration: `conversation()` and `pipeline()` open a span; `step()` is gone

This note covers a breaking change in the Python (`ctxflow-otel`), Node.js (`@ctxflow/otel`) and PHP (`ctxflow/otel`) SDKs. It belongs to the next release of each SDK; the release notes link here. The rules are in [the SDK specification](sdk-spec.md), sections 4.3 and 4.8.

## What changed

| Before | Now |
|---|---|
| `conversation(...)` only changed the baggage. | It opens a span `conversation` (kind INTERNAL) that carries `gen_ai.conversation.id`, `user.id`, `session.id` and `ctxflow.conversation.title`. The baggage is still on by default. |
| `pipeline(id, name, parent)` only changed the baggage. | It opens a span `pipeline <name>` (`pipeline` with no name) that carries `ctxflow.pipeline.id`, `ctxflow.pipeline.name` and `ctxflow.pipeline.parent_id`. The baggage is still on by default. |
| `step(name, inputs, attempt)` was a separate helper and span. | Removed, with the `Step` type. Use `pipeline(id, step=name, inputs=..., attempt=...)`: the span is `step <name>`, carries the pipeline keys and the same `ctxflow.step.*` attributes, and `.output(value, derived_from)` is on the object that `pipeline` gives to the block. |
| The parent of a nested pipeline came from the baggage. | It is `parent` if given, else the id of the enclosing `pipeline` block of the same process (a context variable), else the pipeline of incoming baggage. |
| `ingest_span` and `data_write_span` had the pipeline id only through the baggage. | Inside a `pipeline` block they also write `ctxflow.pipeline.id` themselves (`ingest_span` is Python only). |

## New option: `propagate`

`propagate` is `True` by default, so the baggage behaves as before: the identity processor copies the keys to every span started inside, and the baggage propagator sends them to other services. With `propagate=False` (`{ propagate: false }` in JavaScript, `propagate: false` in PHP) the mark is on the wrapper span only: no baggage, nothing is copied to the spans inside, nothing travels. The conversation title never goes in the baggage in either mode. The pipeline id stays available inside the block to `ingest_span`, `data_write_span` and a nested `pipeline`, whatever `propagate` says.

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
6. `turn=` of `conversation()` is unchanged in this release.
