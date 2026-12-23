# Changelog

All notable changes to `ctxflow-semconv`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.7.1] - 2026-12-23

No key is removed or renamed.

### Added

- Selection steps, the steps of an application that receive retrieved items and pass on only some of them: the span name `retrieval.select`, the value `select` of `ctxflow.tool.kind`, and the keys `ctxflow.selection.name`, `ctxflow.selection.reason`, `ctxflow.selection.input_ids`, `ctxflow.selection.input_hashes`, `ctxflow.selection.input_scores` and `ctxflow.selection.input_metadata`. What the step kept is in `ctxflow.retrieval.item_*`.
- `ctxflow.source_modified_at` on `ingest.parse`: when the document changed in its source system, as the application gives it.

### Changed

- Registry descriptions: they use plain words ("source keys") instead of internal section codes, and `ctxflow.retrieval.item_*` says what it holds on a rerank or select span. The generated Python, TypeScript and PHP constants and the JSON Schemas follow.

## [0.7.0] - 2026-12-21

No changes to the conventions.

### Fixed

- The source distribution is built with `uv_build` 0.13, which writes the pax tar format that PyPI requires for new uploads (0.6.0 used GNU tar headers).

## [0.6.0] - 2026-12-15

No key is added, removed or renamed.

### Changed

- Registry descriptions: the contract range is C1-C9, keys that only older data carries are marked deprecated, and `ctxflow.tool.status` points to `ctxflow.call.status`. The generated Python, TypeScript and PHP constants and the JSON Schemas follow.

## [0.5.0] - 2026-12-12

Breaking for code that reads the removed names or the old baggage keys. See the [migration note](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.5.0/docs/migration-span-wrappers.md).

### Added

- `ctxflow.conversation.id` (`CONVERSATION_ID`) and `ctxflow.end_user.id` (`END_USER_ID`): the conversation and the end user, both `baggage` keys. They replace `session.id`, `gen_ai.conversation.id` and `user.id` as the names the SDKs write.
- Agent family: `ctxflow.agent.operation` (`AGENT_OPERATION`, enum `AgentOperation`, value `invoke`) and `ctxflow.agent.name` (`AGENT_NAME`).
- LLM family: `ctxflow.llm.operation` (enum `LlmOperation`), `ctxflow.llm.model`, `ctxflow.llm.provider` and the token counts `ctxflow.llm.tokens.input`, `.output`, `.cache_read`, `.cache_write` and `.reasoning`.
- Tool family: `ctxflow.tool.kind` (enum `ToolKind`), `ctxflow.tool.name` (constant `CTXFLOW_TOOL_NAME`, because `TOOL_NAME` already names the OpenInference key `tool.name`) and `ctxflow.tool.call_id`.
- `ctxflow.ingest.operation` (`INGEST_OPERATION`, enum `IngestOperation`): the kind of an `ingest.*` span, so a receiver does not read it from the span name.
- Application call family `ctxflow.call.*` (`protocol`, `operation`, `host`, `port`, `scheme`, `target`, `target_template`, `system`, `status_code`, `graphql_type`, `server`, `pair_id`) and `ctxflow.call.status` (enum `CallStatus`).
- `ctxflow.retrieval.item_scores` (the score of each returned item) and `ctxflow.retrieval.item_metadata` (one JSON object per returned item, C1 keys only).
- Conformance vectors: `data-write.json` expects `ctxflow.data.operation` = `write`.

### Changed

- Requires Python 3.11 or later (was 3.12).
- The registry defines only `ctxflow.*` attributes as the names the SDKs write. `session.id`, `gen_ai.conversation.id` and `user.id` are no longer `baggage` keys (`BAGGAGE_KEYS` holds the `ctxflow.*` keys only); their briefs say that a receiver reads them as sources of the `ctxflow.*` keys and that the SDKs do not write them.
- `ctxflow.agent.id` is a stable id chosen by the application (or the MCP gateway token); without it a receiver uses the agent name.
- `ingest.delete` (`ctxflow.chunks.ids`): with chunk ids only those chunks leave the index; without chunk ids the whole document named by the source id does.
- An error raised in a pipeline block outside a step is recorded on the active span, and its `exception` event carries `ctxflow.pipeline.id` (and `ctxflow.pipeline.name` when set).
- The description of the package says "key lists" instead of "dialect maps".

### Deprecated

- `ctxflow.turn` (`TURN`): the turn index is the rank of the turn by start time inside the conversation. The SDKs do not write it, and it is no longer a `baggage` key.
- `ctxflow.retrieval.tool` (`RETRIEVAL_TOOL`): use `ctxflow.tool.kind` = `retrieval`.

### Removed

- The dialect maps (OpenInference, OTel GenAI, OpenLLMetry) and everything built on them: `DIALECTS`, `ContentKey`, `ContentKind`, `Dialect`, `content_kind()` and `is_content_key()`. `is_gated_key()` stays. The `content-keys.json` schema keeps only the `gated` and `baggage` key lists.
- Upgrade: stop calling `content_kind()` / `is_content_key()` (they have no replacement), and read `ctxflow.conversation.id` and `ctxflow.end_user.id` instead of `session.id`, `gen_ai.conversation.id` and `user.id`.

## [0.3.1] - 2026-12-05

Version aligned with the 0.3.1 release; no changes.

## [0.3.0] - 2026-12-04

### Added

- Contract C8 (`registry/c8-pipeline.yaml`): `ctxflow.pipeline.{id,name,parent_id}` and `ctxflow.step.{name,attempt,input_*,output_*,output_derived_counts,output_derived_from,truncated}`, the enum `ArtifactBasis` (`declared`, `value`, `value_hash`) and the span name `STEP_SPAN_FMT` (`step {name}`).
- Registry type `int[]` (JSON Schema `{"type": "array", "items": {"type": "integer"}}`), and an `enum` on a `string[]` attribute.
- Registry field `baggage: true` (only on `string` and `int` keys) and the generated list `BAGGAGE_KEYS` (Python, TypeScript, PHP): the keys the SDKs copy from the baggage to every span. It has `session.id`, `gen_ai.conversation.id`, `user.id`, `ctxflow.turn` and the three pipeline keys.
- Conformance vectors `plain-value.json` (the id and basis of a value of a step, and the arguments of `artifact()`) and `step.json` (the C8 attributes of a step). `identity.json` has new cases for the pipeline keys and a new section `pipeline` (`pipeline()` arguments and outer baggage to baggage, or the invalid argument). The existing cases do not change.

### Changed

- `SEMCONV_VERSION`, the `$id` of the schemas and `ctxflow.semconv.version` are `0.3.0`.
- Briefs only: the `ingest.*` spans are steps with a known name that handle one document (the generic one is `step`); the `Confidence` enum is the one of the retired observer, not the confidence of the edges of a step; `ctxflow.agent.id` no longer says "workflow"; with deterministic ids a new source version gives new chunks. `registry/README.md` lists `bool[]` and `int[]` and the `baggage` field.
- Mixed fleets: a service on an SDK older than 0.3 does not copy the `ctxflow.pipeline.*` baggage keys, so its spans lose the pipeline (no error). A receiver on an older semconv drops the `ctxflow.pipeline.*` and `ctxflow.step.*` keys: update the receiver before the SDKs.

## [0.2.5] - 2026-12-02

No attribute changes.

### Added

- Conformance vectors `as-id.json` (`as_id`: strings, integers as digits, anything else empty) and `chunk-text-hashes.json` (`chunk_text_hashes`: empty string where there is no text), generated from the Python SDK by `tools/vectors_gen.py`.

### Changed

- `text-hash.json`: more cases (BOM, NEL, NBSP, ideographic space, LS and PS, zero-width space, combining marks, emoji, ASCII separators).
- `source-hash.json`: each case carries the `text` field when its bytes are valid UTF-8; new cases (BOM, emoji with Unicode spaces, NUL, invalid UTF-8).

## [0.2.4] - 2026-12-02

### Changed

- Content keys of the `otel-core` dialect: `url.full`, `url.query`, `http.url`, `http.target` and `graphql.document` (they can hold ids, tokens, query values or user data), next to the existing `exception.*` and `db.*` keys.

### Deprecated

- C7 keys that no SDK emits and the core does not read, kept in the registry and the generated files; their briefs start with "Deprecated": `ctxflow.data.record_tags`, `ctxflow.data.result_hash` and `ctxflow.data.query_hash` (records are declared by id and version, not by value), `ctxflow.usage.stale_records` and `ctxflow.usage.unknown_records` (record currency comes from versions), and the `DataOmissionKind.STALE_DATA` member (replaced by the `stale_context` omission).

### Added

- Conformance vector `data-operation.json`: the `ctxflow.data.operation` attribute of `data_operation()` for each case, run by the Python, JS and PHP SDKs.

- `ctxflow.data.operation` (`DATA_OPERATION`, C7) and the `DataOperation` enum (`read`, `write`, `update`, `delete`): what a tool or a call does to the client system, as the app declares it.

- Span `data.write` (`DATA_WRITE_SPAN`): one write of records by the app or an ETL, with `ctxflow.data.source`, `ctxflow.data.record_ids` and `ctxflow.data.record_versions` (the new versions, same order as the ids). Conformance vector `data-write.json`, run by the Python, JS and PHP SDKs.

- Conformance vector `data-read.json`: the C7 attributes of `data_read()` for each case of arguments, run by the Python, JS and PHP SDKs.
- `ctxflow.source_title` (`SOURCE_TITLE`, C1): readable title of the document in its source system. Optional text, at most 256 characters.
- `ctxflow.conversation.title` (`CONVERSATION_TITLE`, C3): readable title of the conversation, set by the application. Optional text, at most 256 characters. Do not send it in baggage.
- Registry mark `gated` for keys that are not content but that the consumer decides whether to keep (both new keys use it). Generated as `GATED_KEYS` and `is_gated_key(key)` (Python), `GATED_KEYS` and `isGatedKey(key)` (TS), `GATED_KEYS` and `Semconv::isGatedKey($key)` (PHP), `gatedKeys` in `schema/content-keys.json` and `x-ctxflow-gated` in the attribute JSON Schema.

## [0.2.3] - 2026-11-30

### Changed

- Package pages: more keywords; `Source` and `Issues` links on PyPI; `authors` and `support` (issues, source, docs) in the Composer package `ctxflow/semconv`.

## [0.2.2] - 2026-11-29

### Deprecated

- The context usage judgement was removed from ctxflow; the core ignores what follows. It stays in the registry and the generated files. C5 (SDK 0.2.0/0.2.1 and the 0.2.0/0.2.1 collector still emit these, so the core ignores them): `ctxflow.usage.chunk_ids`, `scores`, `used_chunk_ids`, `method`, `threshold`, `complete`, `expected_retrievals` and `found_retrievals`, the `USAGE_METHOD_LEXICAL` value, the `USAGE_SPAN_NAME` span name (`ctxflow.usage`). No edge producer ever emitted the rest, and the core no longer produces or reads it: C5 `OmissionKind.CONTEXT_IGNORED`. C7: `ctxflow.usage.record_ids` and `used_record_ids`, the `USAGE_METHOD_VALUE_MATCH` value and the `DataOmissionKind.CONTEXT_IGNORED` member. Their briefs start with "Deprecated". `ctxflow.usage.stale_records` and `unknown_records` (C6 currency) are not part of this.

### Removed

- The conformance vectors `usage-score.json` and `usage-turns.json`, and the usage fields of `config.json`. The generator is now `tools/vectors_gen.py` (was `tools/usage_vectors_gen.py`).

### Changed

- `ctxflow.retrieval.tool`: the brief no longer mentions `CTXFLOW_USAGE_RETRIEVAL_TOOLS`.
- `ctxflow.retrieval.tool`: the brief now says where the core reads it (ctxflow tool-call spans only, where it makes the call count as a retrieval call, not as delivered chunks); OpenInference TOOL and GenAI `execute_tool` spans ignore it.

## [0.2.1] - 2026-11-29

### Added

- `RESOURCE_SEMCONV_VERSION` (`ctxflow.semconv.version`), the resource attribute every SDK writes with the contract version (`SEMCONV_VERSION`; in Python the version of this package).
- Conformance vectors for the SDKs: `config.json` (`CTXFLOW_*` environment to config or the invalid variable, and the `OTEL_*` exporter defaults) and `identity.json` (baggage to span attributes and warnings; `conversation()` arguments to baggage or error). Generated from the Python SDK by `tools/usage_vectors_gen.py`.
- `config.json` cases for `CTXFLOW_USAGE_THRESHOLD` with non-ASCII digits (Arabic-Indic, full-width, mixed, in the exponent): Python `float()` reads every Unicode Nd digit, and the spec now states the grammar.
- `identity.json`: cases whose valid turn needs more than 53 bits carry `int64_only: true` (an SDK without int64 attributes expects the drop and the warning, or skips them).
- PHP constants: `generated/php/Semconv.php`, one `final class Ctxflow\Semconv\Semconv` with the constants, the dialect maps and `contentKind()` / `isContentKey()`.
- npm package `@ctxflow/semconv` (`packages/semconv-js`), built from `generated/ts/semconv.ts`. Not published yet.
- `composer.json` (`ctxflow/semconv`) so the generated PHP class installs with Composer (classmap of `generated/php/`). The PHP SDK `ctxflow/otel` uses it through a path repository; the Packagist split is a release task.

## [0.2.0] - 2026-11-26

First release. Generated files carry version 0.2.0 (`SEMCONV_VERSION` in TypeScript, schema `$id`, `content-keys.json`). `ctxflow-otel` 0.2.0 requires `ctxflow-semconv>=0.2,<0.3`.

### Added

- C1: `ctxflow.chunks.text_hashes`, the write-side chunk identity (the same hash as `ctxflow.retrieval.item_hashes`). Ids leave as the vector store holds them and content hashes are plain sha256 (no custody, no keyed values).
- `ctxflow.data.query_hash`, `ctxflow.data.result_hash` and `ctxflow.action.params_hash`: plain sha256 of the text of the span. `db.query.text` and `db.statement` are content keys of the `otel-core` dialect.
- C4: read-side item identity of a retrieval span (`ctxflow.retrieval.item_ids`, `item_hashes`, `item_verifiable`, type `bool[]`) and `ctxflow.retrieval.tool` (a tool call whose result lists retrieved items).
- C6: `ambiguous` member of the `SourceState` enum.
- Language-neutral conformance vectors in `ctxflow_semconv/conformance/` (`conformance_vectors(name)`), for every implementation (the Python SDK, the collector processor, other SDKs): `usage-score.json`, `usage-turns.json`, `text-hash.json`, `source-hash.json` (plain sha256) and `chunk-id.json` (deterministic chunk ids). Generated by `tools/usage_vectors_gen.py` (`make gen`).

### Deprecated

- The observer contract of pre-release builds (the edge worker is retired): the `ctxflow.observe.*` attributes, the `index.change` and `source.version` spans, the `ObserveLevel` enum and the adapter schema (`adapter_schema()`). They stay in the registry and the generated files so that data from pre-release builds can be read; nothing produces them.

## [0.1.0] - 2026-11-21

First version, not published: C1-C7 constants, JSON Schema of the span attributes and the content-key maps for OpenInference, OTel GenAI and OpenLLMetry, generated from one registry.
