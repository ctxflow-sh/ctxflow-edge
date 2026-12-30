<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\Context\Context;
use Psr\SimpleCache\CacheInterface;

/**
 * Run `$block` with the spans started inside marked with the conversation (see `Conversation::start()`). No span is
 * opened: a turn or a step inside carries the marks, and without an active span it starts a trace. By default the marks
 * are in the process-local context only and the block removes the conversation keys of an outer block from the
 * baggage. With `$propagate` the identity also goes in the baggage, which travels in plain headers to every service
 * called, third parties too.
 * Returns what `$block` returns and restores the context on exit. An exception is recorded on the active span, if any
 * (ERROR status), and propagates unchanged.
 * With `$turn` (an agent name) the block also opens that agent's turn, the span `invoke_agent <turn>`, as `agentTurn()`
 * does inside this conversation, and receives it (`AgentTurn`); an exception is recorded on the turn span too. The turn
 * span is the mark, so the block never warns.
 *
 * @template T
 * @param callable(AgentTurn): T|callable(): T $block
 * @return T
 */
function conversation(
    callable $block,
    string $conversationId,
    ?string $endUserId = null,
    ?string $title = null,
    bool $propagate = false,
    ?string $turn = null,
): mixed {
    $checkedTurn = $turn === null ? null : Conversation::text('turn', $turn);
    $outer = Span::getCurrent();
    $scope = Conversation::start($conversationId, $endUserId, $title, $propagate);
    $use = Context::getCurrent()->get(IdentityProcessor::useKey(false));
    try {
        return $checkedTurn === null ? $block() : agentTurn($block, $checkedTurn);
    } catch (\Throwable $e) {
        // The span that was active at entry gets the error; the scope is detached after (finally).
        ActiveSpan::recordError($e, $outer, [Semconv::CONVERSATION_ID => $conversationId]);
        throw $e;
    } finally {
        $scope->detach();
        if ($use instanceof MarkUse && !$use->used) {
            ActiveSpan::warnUnmarked('conversation');
        }
    }
}

/**
 * Run `$block(Prompt $prompt)` with the live version of the prompt `$name`, downloaded from ctxflow, and mark the spans
 * started inside with `ctxflow.prompt.name` and `ctxflow.prompt.version` (sdk-spec 4.11). No span is opened and the
 * span around the block is not marked. The version is chosen when the block starts, from `$key`, else the id of the
 * enclosing conversation, else a random value, so one conversation keeps its version.
 * The download is kept for 60 seconds, in the process and in `$cache` (or the one of `Ctxflow::setPromptCache()`);
 * only the first use waits for it (2 seconds at most). Without a copy the block gets `$fallback`, with a null version
 * and no version mark, or a `RuntimeException` is thrown.
 * Returns what `$block` returns. A block that returns a generator ends before the generator runs: use
 * `Prompt::start()` and `end()` inside the generator.
 *
 * @template T
 * @param callable(Prompt): T $block
 * @return T
 * @throws \InvalidArgumentException on a bad argument; the message starts with its name
 */
function prompt(
    callable $block,
    string $name,
    ?string $key = null,
    ?string $fallback = null,
    ?CacheInterface $cache = null,
): mixed {
    $prompt = Prompt::start($name, $key, $fallback, $cache);
    try {
        return $block($prompt);
    } finally {
        $prompt->end();
    }
}

/**
 * The C7 attributes of a record read (see `DataRead::attributes()`), for a span you write yourself.
 *
 * @return array<non-empty-string, string|int|bool|list<string>>
 */
function dataRead(
    mixed $kind,
    mixed $source,
    mixed $ids,
    mixed $versions = null,
    mixed $status = null,
    mixed $rowCount = null,
    mixed $truncated = null,
    mixed $title = null,
): array {
    return DataRead::attributes($kind, $source, $ids, $versions, $status, $rowCount, $truncated, $title);
}

/** Write the C7 attributes of a record read on the current span: call it inside the tool (see `DataRead::declare()`). */
function declareDataRead(
    mixed $kind,
    mixed $source,
    mixed $ids,
    mixed $versions = null,
    mixed $status = null,
    mixed $rowCount = null,
    mixed $truncated = null,
    mixed $title = null,
): void {
    DataRead::declare($kind, $source, $ids, $versions, $status, $rowCount, $truncated, $title);
}

/**
 * The C7 attribute of a declared operation (see `DataOperation::attributes()`), for a span you write yourself.
 *
 * @return array<non-empty-string, string>
 */
function dataOperation(mixed $operation): array
{
    return DataOperation::attributes($operation);
}

/** Write the declared operation on the current span: call it inside the tool or the call (see `DataOperation::declare()`). */
function declareDataOperation(mixed $operation): void
{
    DataOperation::declare($operation);
}

/**
 * The C7 attributes of a record write (see `DataWrite::attributes()`), for a span you write yourself.
 *
 * @return array<non-empty-string, string|list<string>>
 */
function dataWrite(mixed $source, mixed $ids, mixed $versions = null): array
{
    return DataWrite::attributes($source, $ids, $versions);
}

/**
 * Run `$block` inside a `data.write` span with the ids and new versions of the records it wrote (see `DataWrite::span()`).
 *
 * @template T
 * @param callable(): T $block
 * @return T
 */
function dataWriteSpan(callable $block, mixed $source, mixed $ids, mixed $versions = null): mixed
{
    return DataWrite::span($block, $source, $ids, $versions);
}

/**
 * Run `$block` as one agent turn: an `invoke_agent <agent>` span (GenAI semconv) that is current while
 * the block runs, so the LLM calls inside nest under it. A receiver identifies the turn
 * from this span. An exception is recorded (ERROR status, `error.type`) and rethrown unchanged. The block
 * receives the turn: `$turn->setInput($question)` and `$turn->setOutput($answer)` set `input.value` and
 * `output.value` on the span, as plain text. A block without parameter works.
 *
 * @template T
 * @param callable(AgentTurn): T $block
 * @return T
 */
function agentTurn(callable $block, string $agent): mixed
{
    $span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
        ->spanBuilder("invoke_agent $agent")
        ->setSpanKind(SpanKind::KIND_INTERNAL)
        ->setAttribute(Semconv::AGENT_OPERATION, Semconv::AGENT_OPERATION_INVOKE)
        ->setAttribute(Semconv::AGENT_NAME, $agent)
        ->startSpan();
    return SpanBlock::run($span, static fn(): mixed => $block(new AgentTurn($span)));
}

/**
 * Run `$block` as one tool call: an `execute_tool <name>` span that is current while the block runs, with
 * `ctxflow.tool.kind` `tool`, `ctxflow.tool.name` and, if given, `ctxflow.tool.call_id` (the id the model gave to the
 * call). The status stays unset when the block returns. An exception is recorded (ERROR status, `error.type`) and
 * rethrown unchanged. Use it when no instrumentation makes a span for the tool calls of your agent. `$name` and
 * `$callId` are non-empty and trimmed (`InvalidArgumentException` otherwise).
 *
 * @template T
 * @param callable(): T $block
 * @return T
 */
function tool(callable $block, string $name, ?string $callId = null): mixed
{
    $checkedName = Conversation::text('name', $name);
    $checkedCallId = $callId === null ? null : Conversation::text('callId', $callId);
    $builder = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
        ->spanBuilder(Semconv::OPERATION_EXECUTE_TOOL . " $checkedName")
        ->setSpanKind(SpanKind::KIND_INTERNAL)
        ->setAttribute(Semconv::TOOL_KIND, Semconv::TOOL_KIND_TOOL)
        ->setAttribute(Semconv::CTXFLOW_TOOL_NAME, $checkedName);
    if ($checkedCallId !== null) {
        $builder->setAttribute(Semconv::TOOL_CALL_ID, $checkedCallId);
    }
    return SpanBlock::run($builder->startSpan(), $block);
}

/**
 * Wrap a step that receives a list and returns the items it passes on (see `Selection::wrap()`).
 *
 * @param (callable(mixed): mixed)|null $key
 * @return \Closure(mixed...): mixed
 */
function selection(callable $block, string $name, ?string $reason = null, ?string $source = null, ?callable $key = null): \Closure
{
    return Selection::wrap($block, $name, $reason, $source, $key);
}

/**
 * Run `$block(SelectionStep $step)` as a selection step over `$items` (see `Selection::span()`).
 *
 * @template T
 * @param callable(SelectionStep): T $block
 * @param (callable(mixed): mixed)|null $key
 * @return T
 */
function selectionSpan(callable $block, string $name, mixed $items, ?string $reason = null, ?string $source = null, ?callable $key = null): mixed
{
    return Selection::span($block, $name, $items, $reason, $source, $key);
}

/**
 * Run `$block(Pipeline $run)` with the spans started inside marked with the pipeline (see `Pipeline::start()`).
 * Without `$step` no span is opened. With `$step` the span `step <step>` is opened, with the inputs; the outputs
 * declared with `$run->output()` go on it when the block ends, and an exception marks it as an error (the message is
 * the description), is recorded and rethrown. Without an active span a step starts a trace.
 * By default the pipeline keys are in the process-local context only and the block removes the pipeline keys of an
 * outer block from the baggage. With `$propagate` they are also in the baggage, which travels in plain headers to every
 * service called, third parties too. Without `$step` an exception is recorded on the active span, if any.
 *
 * @template T
 * @param callable(Pipeline): T $block
 * @param iterable<mixed> $inputs
 * @return T
 */
function pipeline(
    callable $block,
    string $pipelineId,
    ?string $name = null,
    ?string $parent = null,
    ?string $step = null,
    iterable $inputs = [],
    ?int $attempt = null,
    bool $propagate = false,
): mixed {
    $run = Pipeline::start($pipelineId, $name, $parent, $step, $inputs, $attempt, $propagate);
    try {
        return $block($run);
    } catch (\Throwable $e) {
        $run->end($e);
        throw $e;
    } finally {
        $run->end();
    }
}

/**
 * Run `$block(Pipeline $run)` as a step of the pipeline around it: the same span as `pipeline($block, <that id>, step:
 * $name, inputs: $inputs, attempt: $attempt)` (`step <name>`, the step attributes, `$run->output()`). The pipeline is
 * the enclosing `pipeline()` block of this process, else the one in the baggage. Outside any pipeline the span is made
 * anyway, with no `ctxflow.pipeline.*` keys, and one warning is logged: the step belongs to no run. An exception marks
 * the span as an error and is rethrown.
 * The step does not inherit `$propagate` from the pipeline around: pass `propagate: true` to put the pipeline keys in
 * the baggage for the step.
 *
 * @template T
 * @param callable(Pipeline): T $block
 * @param iterable<mixed> $inputs
 * @return T
 */
function step(callable $block, string $name, iterable $inputs = [], ?int $attempt = null, bool $propagate = false): mixed
{
    $run = Pipeline::step($name, $inputs, $attempt, $propagate);
    try {
        return $block($run);
    } catch (\Throwable $e) {
        $run->end($e);
        throw $e;
    } finally {
        $run->end();
    }
}

/** An artifact of a step: its kind, id and optional hash (see `Artifact`). */
function artifact(string $kind, string|int $id, ?string $hash = null): Artifact
{
    return new Artifact($kind, $id, $hash);
}

/** Unicode NFC, white space runs as one space, trimmed (see `Hash::normalizeText()`). */
function normalizeText(string $text): string
{
    return Hash::normalizeText($text);
}

/** sha256 (hex) of the normalized text, null if nothing is left (see `Hash::textHash()`). */
function textHash(string $text): ?string
{
    return Hash::textHash($text);
}

/** The hash of a text for the data and action hashes (see `Hash::contentHash()`). */
function contentHash(string $text): ?string
{
    return Hash::contentHash($text);
}

/** A chunk id as the store holds it: a string or an integer, else `''` (see `Hash::asId()`). */
function asId(mixed $value): string
{
    return Hash::asId($value);
}

/** `ctxflow.source_hash` of a document: sha256 (hex) of its bytes (see `Hash::sourceHash()`). */
function sourceHash(string $data): string
{
    return Hash::sourceHash($data);
}

/** Deterministic chunk id (C2) of the coordinates of a chunk (see `Hash::chunkId()`). */
function chunkId(string $sourceId, string $sourceVersion, string $chunkerVersion, string|int $ordinal): string
{
    return Hash::chunkId($sourceId, $sourceVersion, $chunkerVersion, $ordinal);
}

/**
 * The text hash of each chunk text, `''` where there is none (see `Hash::chunkTextHashes()`).
 *
 * @param iterable<string|null> $texts
 * @return list<string>
 */
function chunkTextHashes(iterable $texts): array
{
    return Hash::chunkTextHashes($texts);
}

/**
 * The `ctxflow.source_modified_at` attribute of `$value`, for a span you write yourself (see `SourceModifiedAt`).
 *
 * @return array<non-empty-string, string>
 */
function sourceModifiedAtAttributes(mixed $value): array
{
    return SourceModifiedAt::attributes($value);
}

/**
 * Run `$fn` so that every `ingest.parse` span started inside carries `$value`, when the document read there changed
 * in its source system: wrap the read of ONE document (see `SourceModifiedAt::run()`).
 *
 * @template T
 * @param callable(): T $fn
 * @return T
 */
function sourceModifiedAt(mixed $value, callable $fn): mixed
{
    return SourceModifiedAt::run($value, $fn);
}

Ctxflow::bootstrap();
