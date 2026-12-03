<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\ScopeInterface;
use Throwable;

/**
 * A named step with artifacts in and out (sdk-spec 4.8): the span `step <name>`. `Step::start()` opens it
 * with the inputs; `output()` declares the outputs and what each one derives from; `end()` writes them on
 * the span and closes it, with an error if you pass one.
 */
final class Step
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
        private readonly string $name,
        private readonly ?int $attempt,
        private readonly StepLedger $ledger,
        private readonly SpanInterface $span,
        private readonly ScopeInterface $scope,
    ) {}

    /**
     * Open the span `step <name>` with the inputs and make it current; the caller MUST `end()` it (use `finally`).
     * `$attempt` (an integer from 1) is written only if you pass it: the SDK does not count retries.
     *
     * @param iterable<mixed> $inputs strings, integers, `Bytes` or `Artifact`
     * @throws InvalidArgumentException on a bad argument; the message starts with its name
     */
    public static function start(string $name, iterable $inputs = [], ?int $attempt = null): self
    {
        $checked = Conversation::text('name', $name);
        $ledger = new StepLedger($inputs);
        $checkedAttempt = self::attempt($attempt);
        $span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
            ->spanBuilder(str_replace('{name}', $checked, Semconv::STEP_SPAN_FMT))
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttributes(self::build($checked, $checkedAttempt, $ledger, self::MAX_ITEMS))
            ->startSpan();

        return new self($checked, $checkedAttempt, $ledger, $span, $span->activate());
    }

    public function span(): SpanInterface
    {
        return $this->span;
    }

    /**
     * Declare an output and the inputs it derives from (`null`: all of them).
     *
     * @param iterable<mixed>|null $derivedFrom
     * @throws InvalidArgumentException on a bad value, or when the step has ended (the message starts with `output`)
     */
    public function output(mixed $value, ?iterable $derivedFrom = null): void
    {
        if ($this->ended) {
            throw new InvalidArgumentException('output: the step has ended');
        }
        $this->ledger->addOutput($value, $derivedFrom);
    }

    /**
     * Write the outputs on the span, mark an error if `$error` is given, close the span and restore the context.
     * The second call does nothing.
     */
    public function end(?Throwable $error = null): void
    {
        if ($this->ended) {
            return;
        }
        $this->ended = true;
        $attributes = self::build($this->name, $this->attempt, $this->ledger, self::MAX_ITEMS);
        if (($attributes[Semconv::STEP_TRUNCATED] ?? false) === true) {
            self::logWarning(sprintf('step %s: a list reached %d items and the rest was left out', $this->name, self::MAX_ITEMS));
        }
        foreach (self::OUTPUT_ATTRIBUTES as $key) {
            if (isset($attributes[$key])) {
                $this->span->setAttribute($key, $attributes[$key]);
            }
        }
        if ($error !== null) {
            $this->span->recordException($error);
            $this->span->setStatus(StatusCode::STATUS_ERROR, $error->getMessage());
        }
        $this->scope->detach();
        $this->span->end();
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
