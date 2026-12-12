<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ContextInterface;
use OpenTelemetry\Context\ScopeInterface;
use Throwable;

/**
 * The pipeline mark, and the step span (sdk-spec 4.8). `Pipeline::start()` makes the pipeline keys
 * (`ctxflow.pipeline.id`, and the name and the parent when there are) current for the spans started inside. Without a
 * `$step` it opens no span. With a `$step` it opens the span `step <step>`, with the inputs, and makes it current;
 * `output()` declares the outputs and what each one derives from; `end()` writes them on the span and closes it, with
 * an error if you pass one.
 */
final class Pipeline
{
    use LogsMessagesTrait;

    /** Items per list of a step. A larger `$maxItems` (up to `LIST_LIMIT`, the limit of the receiver) is the caller's risk: a batch over 5 MiB is refused as a whole. */
    public const MAX_ITEMS = 2000;
    public const LIST_LIMIT = 10000;

    private const OUTPUT_ATTRIBUTES = [
        Semconv::STEP_OUTPUT_IDS,
        Semconv::STEP_OUTPUT_KINDS,
        Semconv::STEP_OUTPUT_HASHES,
        Semconv::STEP_OUTPUT_BASIS,
        Semconv::STEP_OUTPUT_DERIVED_COUNTS,
        Semconv::STEP_OUTPUT_DERIVED_FROM,
        Semconv::STEP_TRUNCATED,
    ];

    private bool $ended = false;

    private function __construct(
        private readonly ?string $step,
        private readonly ?int $attempt,
        private readonly StepLedger $ledger,
        private readonly ?SpanInterface $span,
        private readonly ScopeInterface $scope,
        private readonly ?SpanInterface $outer = null,
        /** @var array<non-empty-string, string> The run mark, for the exception event of an error with no span of its own. */
        private readonly array $errorEvent = [],
        private readonly ?MarkUse $use = null,
    ) {}

    /**
     * Make the pipeline mark current; the caller MUST `end()` it (use `finally`). Without a `$step` no span is opened.
     * With a `$step` the span `step <step>` is opened and made current; without an active span it starts a trace.
     * The parent is `$parent` if given, else the id of the enclosing pipeline of this process when it is another
     * one (else the pipeline of the incoming baggage, else none). The same id reopens that pipeline: it keeps its
     * parent and name unless they are passed. The name is kept only with the same id. It is a job name (low
     * cardinality), never user text: it may travel in the baggage.
     * By default the pipeline keys are in a process-local context key only (the spans of this process carry them, the
     * baggage does not) and the block removes the pipeline keys of an outer block from the baggage. With `$propagate`
     * they also go in the baggage, which the propagator sends in plain headers to every service called, third parties too.
     * Without a `$step`, the span active at the call gets the same marks, unless it already belongs to another
     * pipeline (first mark wins), a block that marks no span at all logs one warning, and `end($error)` records the
     * error on the active span, if any. `$inputs` and `$attempt` need a `$step`;
     * `$attempt` (an integer from 1) is `ctxflow.step.attempt`, written only if you pass it: the SDK does not count retries.
     *
     * @param iterable<mixed> $inputs strings, integers, `Bytes` or `Artifact`
     * @throws InvalidArgumentException on a bad argument; the message starts with its name
     */
    public static function start(
        string $pipelineId,
        ?string $name = null,
        ?string $parent = null,
        ?string $step = null,
        iterable $inputs = [],
        ?int $attempt = null,
        bool $propagate = false,
    ): self {
        $id = Conversation::text('pipelineId', $pipelineId);
        $checkedName = $name === null ? null : Conversation::text('name', $name);
        $checkedParent = $parent === null ? null : Conversation::text('parent', $parent);
        if ($checkedParent === $id) {
            throw new InvalidArgumentException('parent must differ from pipelineId');
        }
        $checkedStep = $step === null ? null : Conversation::text('step', $step);
        $ledger = new StepLedger($inputs);
        if ($checkedStep === null && ($attempt !== null || $ledger->inputs() !== [])) {
            throw new InvalidArgumentException('inputs and attempt need a step');
        }
        $checkedAttempt = self::attempt($attempt);

        [$outerId, $outerName, $outerParent] = self::enclosing();
        $same = $outerId === $id;
        $markName = $checkedName ?? ($same ? $outerName : null);
        $markParent = $checkedParent ?? ($same ? $outerParent : $outerId);

        $context = Context::getCurrent()->with(IdentityProcessor::pipelineKey(), [$id, $markName, $markParent]);
        // Without `$propagate` the block does not inherit the outer pipeline either: it drops its keys.
        $builder = Baggage::fromContext($context)->toBuilder();
        $propagate ? $builder->set(Semconv::PIPELINE_ID, $id) : $builder->remove(Semconv::PIPELINE_ID);
        foreach ([Semconv::PIPELINE_NAME => $markName, Semconv::PIPELINE_PARENT_ID => $markParent] as $key => $value) {
            $propagate && $value !== null ? $builder->set($key, $value) : $builder->remove($key);
        }
        $context = $builder->build()->storeInContext($context);
        // The block's own use of the mark, also for a step: a reopen with the same id shares it.
        $use = IdentityProcessor::blockUse(true, IdentityProcessor::currentPipelineMark($context)[Semconv::PIPELINE_ID] ?? null, $id, $context);
        $context = $context->with(IdentityProcessor::useKey(true), $use);
        if ($checkedStep === null) {
            // No span of its own: `end($error)` records on the span that is active now, before it detaches.
            $errorEvent = [Semconv::PIPELINE_ID => $id];
            if ($markName !== null) {
                $errorEvent[Semconv::PIPELINE_NAME] = $markName;
            }
            // The span active now gets the same marks the processor writes on spans started inside (first mark
            // wins); a block that marks no span at all logs one warning when it ends.
            if (ActiveSpan::mark(Semconv::PIPELINE_ID, $id, IdentityProcessor::currentPipelineMark($context), $outerId)) {
                $use->used = true;
            }

            return new self(null, null, $ledger, null, $context->activate(), Span::getCurrent(), $errorEvent, $use);
        }
        $attributes = [Semconv::PIPELINE_ID => $id];
        if ($markName !== null) {
            $attributes[Semconv::PIPELINE_NAME] = $markName;
        }
        if ($markParent !== null) {
            $attributes[Semconv::PIPELINE_PARENT_ID] = $markParent;
        }

        return self::open($checkedStep, $checkedAttempt, $ledger, $attributes, $context);
    }

    /**
     * Make the step span `step <name>` of the pipeline around current (the same one as `start(<its id>, step: ...)`).
     * Outside any pipeline the span is made anyway, with no `ctxflow.pipeline.*` keys, and one warning is logged:
     * the step belongs to no run because there is no pipeline id. The caller MUST `end()` it (use `finally`).
     *
     * @param iterable<mixed> $inputs strings, integers, `Bytes` or `Artifact`
     * @throws InvalidArgumentException on a bad argument; the message starts with its name
     */
    public static function step(string $name, iterable $inputs = [], ?int $attempt = null, bool $propagate = false): self
    {
        $checkedName = Conversation::text('name', $name);
        [$outerId] = self::enclosing();
        // An id of the baggage is not trusted (an upstream service wrote it): one that fails the check is no pipeline.
        try {
            $validId = $outerId === null ? null : Conversation::text('pipelineId', $outerId);
        } catch (InvalidArgumentException) {
            $validId = null;
        }
        if ($validId !== null) {
            return self::start($validId, step: $checkedName, inputs: $inputs, attempt: $attempt, propagate: $propagate);
        }
        $ledger = new StepLedger($inputs);
        $checkedAttempt = self::attempt($attempt);
        ActiveSpan::warnOnce('step:no-pipeline', 'ctxflow: step opened outside a pipeline: it belongs to no run because there is no pipeline id. Call it inside pipeline(<id>, ...).');

        // The step carries no pipeline key: the pipeline keys of the baggage leave the context of the span.
        $context = Context::getCurrent();
        $builder = Baggage::fromContext($context)->toBuilder();
        $builder->remove(Semconv::PIPELINE_ID);
        $builder->remove(Semconv::PIPELINE_NAME);
        $builder->remove(Semconv::PIPELINE_PARENT_ID);

        return self::open($checkedName, $checkedAttempt, $ledger, [], $builder->build()->storeInContext($context));
    }

    /**
     * Start the step span in `$context` with `$attributes` plus the step ones and make it current.
     *
     * @param non-empty-string $step
     * @param array<non-empty-string, bool|int|string> $attributes
     */
    private static function open(string $step, ?int $attempt, StepLedger $ledger, array $attributes, ContextInterface $context): self
    {
        $attributes += self::build($step, $attempt, $ledger, self::MAX_ITEMS);
        $span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
            ->spanBuilder(str_replace('{name}', $step, Semconv::STEP_SPAN_FMT))
            ->setParent($context)
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttributes($attributes)
            ->startSpan();

        return new self($step, $attempt, $ledger, $span, $span->storeInContext($context)->activate());
    }

    /**
     * The `[id, name, parent]` of the pipeline around the current context: the enclosing block of this process,
     * else the pipeline of the baggage (one that an upstream service sent).
     *
     * @return array{?non-empty-string, ?non-empty-string, ?non-empty-string}
     */
    private static function enclosing(): array
    {
        $local = Context::getCurrent()->get(IdentityProcessor::pipelineKey());
        if (is_array($local) && count($local) === 3) {
            [$id, $name, $parent] = array_values($local);

            return [self::text($id), self::text($name), self::text($parent)];
        }
        $baggage = Baggage::getCurrent();
        return [
            self::text($baggage->getValue(Semconv::PIPELINE_ID)),
            self::text($baggage->getValue(Semconv::PIPELINE_NAME)),
            self::text($baggage->getValue(Semconv::PIPELINE_PARENT_ID)),
        ];
    }

    /** The step span; null in a pipeline without a step, which opens none. */
    public function span(): ?SpanInterface
    {
        return $this->span;
    }

    /**
     * Declare an output of the step and the inputs it derives from (`null`: all of them).
     *
     * @param iterable<mixed>|null $derivedFrom
     * @throws InvalidArgumentException on a bad value, or when the step has ended (the message starts with `output`)
     */
    public function output(mixed $value, ?iterable $derivedFrom = null): void
    {
        if ($this->step === null) {
            throw new InvalidArgumentException('output: the pipeline has no step');
        }
        if ($this->ended) {
            throw new InvalidArgumentException('output: the step has ended');
        }
        $this->ledger->addOutput($value, $derivedFrom);
    }

    /**
     * Write the outputs of the step on the span, mark an error if `$error` is given, close the span and restore the context.
     * Without a step no span is opened: `$error` is recorded on the span that was active when `start()` ran, if it is
     * recording (exception event with the run id and name, ERROR status), and the context is restored. The second call does nothing.
     */
    public function end(?Throwable $error = null): void
    {
        if ($this->ended) {
            return;
        }
        $this->ended = true;
        if ($this->step !== null && $this->span !== null) {
            $attributes = self::build($this->step, $this->attempt, $this->ledger, self::MAX_ITEMS);
            if (($attributes[Semconv::STEP_TRUNCATED] ?? false) === true) {
                self::logWarning(sprintf('step %s: a list reached %d items and the rest was left out', $this->step, self::MAX_ITEMS));
            }
            foreach (self::OUTPUT_ATTRIBUTES as $key) {
                if (isset($attributes[$key])) {
                    $this->span->setAttribute($key, $attributes[$key]);
                }
            }
        }
        if ($this->span !== null && $error !== null) {
            $this->span->recordException($error);
            $this->span->setStatus(StatusCode::STATUS_ERROR, $error->getMessage());
        }
        if ($this->span === null && $error !== null && $this->outer !== null) {
            // No span of its own: the error goes to the span that was active at entry, if any.
            ActiveSpan::recordError($error, $this->outer, $this->errorEvent);
        }
        $this->scope->detach();
        $this->span?->end();
        if ($this->use !== null && !$this->use->used) {
            ActiveSpan::warnUnmarked('pipeline');
        }
    }

    /**
     * The C8 attributes of a step, pure (same output as the Python `step_attributes`).
     *
     * @param mixed $inputs list of values: a string, an integer, `Bytes` or `Artifact`
     * @param mixed $outputs list of `['value' => value, 'derivedFrom' => list of inputs]`; `derivedFrom` absent: every input
     * @param mixed $attempt null or an integer from 1
     * @param mixed $maxItems an integer from 1 to `LIST_LIMIT`
     * @return array<non-empty-string, bool|int|string|list<int>|list<string>>
     * @throws InvalidArgumentException on a bad value; the message starts with the argument name
     */
    public static function attributes(string $name, mixed $inputs, mixed $outputs, mixed $attempt = null, mixed $maxItems = self::MAX_ITEMS): array
    {
        $ledger = new StepLedger($inputs);
        if (!is_iterable($outputs)) {
            throw new InvalidArgumentException('outputs must be a list');
        }
        foreach ($outputs as $output) {
            if (!is_array($output) || !array_key_exists('value', $output)) {
                throw new InvalidArgumentException('outputs must be a list of [value, derivedFrom]');
            }
            $ledger->addOutput($output['value'], $output['derivedFrom'] ?? null);
        }

        return self::build(Conversation::text('name', $name), self::attempt($attempt), $ledger, self::maxItems($maxItems));
    }

    /**
     * The `[id, basis]` of a value a step takes or makes: short text and integers are their own id, long text is
     * its `Hash::contentHash()`, `Bytes` their `Hash::sourceHash()`; an `Artifact` keeps its id. Anything else is
     * an exception that starts with `value`.
     *
     * @return array{string, string}
     * @throws InvalidArgumentException
     */
    public static function plainValueId(mixed $value): array
    {
        return $value instanceof Artifact ? [$value->id, Semconv::ARTIFACT_BASIS_DECLARED] : StepLedger::plain($value, 'value');
    }

    /** @return non-empty-string|null */
    private static function text(mixed $value): ?string
    {
        return is_string($value) && $value !== '' ? $value : null;
    }

    private static function attempt(mixed $attempt): ?int
    {
        if ($attempt === null) {
            return null;
        }
        if (!is_int($attempt) || $attempt < 1) {
            throw new InvalidArgumentException('attempt must be an integer >= 1');
        }

        return $attempt;
    }

    private static function maxItems(mixed $maxItems): int
    {
        if (!is_int($maxItems) || $maxItems < 1 || $maxItems > self::LIST_LIMIT) {
            throw new InvalidArgumentException('max_items must be an integer between 1 and ' . self::LIST_LIMIT);
        }

        return $maxItems;
    }

    /** @return array<non-empty-string, bool|int|string|list<int>|list<string>> */
    private static function build(string $name, ?int $attempt, StepLedger $ledger, int $maxItems): array
    {
        $attributes = [Semconv::STEP_NAME => $name];
        if ($attempt !== null) {
            $attributes[Semconv::STEP_ATTEMPT] = $attempt;
        }
        $inputs = array_slice($ledger->inputs(), 0, $maxItems);
        $attributes += self::lists(
            [Semconv::STEP_INPUT_IDS, Semconv::STEP_INPUT_KINDS, Semconv::STEP_INPUT_HASHES, Semconv::STEP_INPUT_BASIS],
            $inputs,
        );
        $kept = [];
        foreach ($ledger->outputs() as $output) {
            if (!self::fits($output['derived'], $kept, count($inputs), $maxItems)) {
                break;
            }
            $kept[] = $output;
        }
        $attributes += self::lists(
            [Semconv::STEP_OUTPUT_IDS, Semconv::STEP_OUTPUT_KINDS, Semconv::STEP_OUTPUT_HASHES, Semconv::STEP_OUTPUT_BASIS],
            array_map(static fn(array $o): array => $o['ref'], $kept),
        );
        $counts = array_map(static fn(array $o): int => count($o['derived'] ?? []), $kept);
        if (array_sum($counts) > 0) {
            $attributes[Semconv::STEP_OUTPUT_DERIVED_COUNTS] = $counts;
            $attributes[Semconv::STEP_OUTPUT_DERIVED_FROM] = array_merge([], ...array_map(static fn(array $o): array => $o['derived'] ?? [], $kept));
        }
        if (count($kept) < count($ledger->outputs()) || count($ledger->inputs()) > $maxItems) {
            $attributes[Semconv::STEP_TRUNCATED] = true;
        }

        return $attributes;
    }

    /**
     * Whether an output and its whole explicit derivation fit in the lists.
     *
     * @param list<int>|null $derived
     * @param list<array{ref: array<string, string>, derived: list<int>|null}> $kept
     */
    private static function fits(?array $derived, array $kept, int $inputs, int $maxItems): bool
    {
        $used = array_sum(array_map(static fn(array $o): int => count($o['derived'] ?? []), $kept));

        return count($kept) < $maxItems
            && $used + count($derived ?? []) <= $maxItems
            && array_filter($derived ?? [], static fn(int $p): bool => $p >= $inputs) === [];
    }

    /**
     * The parallel lists of inputs or outputs; none for an empty list.
     *
     * @param array{non-empty-string, non-empty-string, non-empty-string, non-empty-string} $keys ids, kinds, hashes and basis keys
     * @param list<array<string, string>> $refs
     * @return array<non-empty-string, non-empty-list<string>>
     */
    private static function lists(array $keys, array $refs): array
    {
        if ($refs === []) {
            return [];
        }
        $attributes = [$keys[0] => array_map(static fn(array $r): string => $r['id'], $refs)];
        if (array_filter($refs, static fn(array $r): bool => $r['kind'] !== '') !== []) {
            $attributes[$keys[1]] = array_map(static fn(array $r): string => $r['kind'], $refs);
        }
        if (array_filter($refs, static fn(array $r): bool => $r['hash'] !== '') !== []) {
            $attributes[$keys[2]] = array_map(static fn(array $r): string => $r['hash'], $refs);
        }
        $attributes[$keys[3]] = array_map(static fn(array $r): string => $r['basis'], $refs);

        return $attributes;
    }
}
