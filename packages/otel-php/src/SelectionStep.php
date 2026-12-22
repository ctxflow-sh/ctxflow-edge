<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use Throwable;

/**
 * One run of a selection step: the `retrieval.select` span, what the step received and what it passes on.
 * `Selection::span()` hands it to its block, which declares what it keeps with `keep()`.
 */
final class SelectionStep
{
    private const ID_FIELDS = ['node_id', 'nodeId', 'id_', 'id'];
    private const TEXT_FIELDS = ['text', 'content', 'pageContent', 'page_content'];
    /** LF, CR, U+2028 and U+2029, as bytes so that invalid UTF-8 is still read. */
    private const LINE_BREAK = '/[\n\r]|\xE2\x80[\xA8\xA9]/';

    /** The source keys: the only metadata of an item that leaves. */
    private const SOURCE_KEYS = [
        Semconv::SOURCE_ID,
        Semconv::SOURCE_VERSION,
        Semconv::SOURCE_HASH,
        Semconv::CHUNKER_VERSION,
        Semconv::EMBED_MODEL,
    ];

    private const INPUT_KEYS = [
        Semconv::SELECTION_INPUT_IDS,
        Semconv::SELECTION_INPUT_HASHES,
        Semconv::SELECTION_INPUT_SCORES,
        Semconv::SELECTION_INPUT_METADATA,
    ];

    private const KEPT_KEYS = [
        Semconv::RETRIEVAL_ITEM_IDS,
        Semconv::RETRIEVAL_ITEM_HASHES,
        Semconv::RETRIEVAL_ITEM_SCORES,
        Semconv::RETRIEVAL_ITEM_METADATA,
    ];

    private readonly SpanInterface $span;

    /** @var array<string, array{id: string, hash: string, score: float|null, metadata: string}> received scalars */
    private array $byScalar = [];

    /** @var array<array{id: string, hash: string, score: float|null, metadata: string}> received items by id */
    private array $byId = [];

    /** @var list<array{id: string, hash: string, score: float|null, metadata: string}> */
    private array $kept = [];

    /** Whether what the step received are objects or arrays: then a bare value it passes on is an id. */
    private bool $receivedObjects = false;

    private bool $declared = false;
    private bool $notList = false;

    /** An item could not be read; `safely()` has warned. */
    private bool $unreadable = false;

    private function __construct(
        private readonly string $name,
        private readonly ?\Closure $key,
        mixed $items,
        ?string $reason,
        ?string $source,
    ) {
        $attributes = [
            Semconv::TOOL_KIND => Semconv::TOOL_KIND_SELECT,
            Semconv::SELECTION_NAME => $name,
        ];
        if ($reason !== null) {
            $attributes[Semconv::SELECTION_REASON] = $reason;
        }
        if ($source !== null) {
            $attributes[Semconv::DATA_SOURCE] = $source;
        }
        $this->span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
            ->spanBuilder(Semconv::RETRIEVAL_SELECT_SPAN)
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttributes($attributes + $this->received($items))
            ->startSpan();
    }

    /**
     * Start the span of a run that received `$items`.
     *
     * @internal Used by `Selection`.
     */
    public static function open(string $name, mixed $items, ?string $reason, ?string $source, ?callable $key): self
    {
        return new self($name, $key === null ? null : $key(...), $items, $reason, $source);
    }

    public function span(): SpanInterface
    {
        return $this->span;
    }

    /**
     * Declare items the step passes on, as items or as ids. Calls add up; `keep([])` says nothing was kept.
     *
     * @param mixed $kept a list (keys, if any, are integers, as after `array_filter()`)
     */
    public function keep(mixed $kept): void
    {
        $this->declared = true;
        if (!self::isList($kept)) {
            $this->notList = true;

            return;
        }
        $added = $this->safely(fn(): array => array_map($this->passed(...), array_values($kept)));
        if ($added === null) {
            $this->unreadable = true;

            return;
        }
        array_push($this->kept, ...$added);
    }

    /**
     * Write what was kept, once the step is done without an error.
     *
     * @internal Used by `Selection`.
     */
    public function finish(): void
    {
        if ($this->unreadable) {
            return;
        }
        if (!$this->declared || $this->notList) {
            ActiveSpan::warnOnce('selection:kept', sprintf(
                'ctxflow: selection %s did not say what it kept (no list was returned or passed to keep()), so no item ids are sent',
                $this->name,
            ));

            return;
        }
        $attributes = self::lists(self::KEPT_KEYS, $this->kept);
        $attributes[Semconv::RETRIEVAL_ITEM_VERIFIABLE] = array_map(
            static fn(array $item): bool => $item['id'] !== '' || $item['hash'] !== '',
            $this->kept,
        );
        $this->span->setAttributes($attributes);
    }

    /** @return array<non-empty-string, list<string>|list<float>> */
    private function received(mixed $items): array
    {
        if (!self::isList($items)) {
            ActiveSpan::warnOnce('selection:input', sprintf(
                'ctxflow: selection %s received %s, not a list, so no input items are sent',
                $this->name,
                get_debug_type($items),
            ));

            return [];
        }

        $this->receivedObjects = $items !== [] && array_filter($items, self::isScalarId(...)) === [];

        return $this->safely(function () use ($items): array {
            $described = [];
            foreach ($items as $item) {
                $entry = $this->describe($item);
                if (self::isScalarId($item)) {
                    $this->byScalar[get_debug_type($item) . ':' . $item] = $entry;
                }
                if ($entry['id'] !== '') {
                    $this->byId[$entry['id']] = $entry;
                }
                $described[] = $entry;
            }

            return self::lists(self::INPUT_KEYS, $described);
        }) ?? [];
    }

    /**
     * A received scalar or the id of a received item stands for that item. Another bare value is an id when the step
     * received objects, else an item like the received ones.
     *
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private function passed(mixed $entry): array
    {
        if (!self::isScalarId($entry)) {
            return $this->describe($entry);
        }

        return $this->byScalar[get_debug_type($entry) . ':' . $entry]
            ?? $this->byId[Hash::asId($entry)]
            ?? ($this->receivedObjects ? self::bare($entry) : $this->describe($entry));
    }

    /**
     * A bare string or int is an id, unless it reads as text: then only its hash leaves.
     *
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private static function bare(string|int|float $value): array
    {
        $isText = is_string($value)
            && (preg_match(self::LINE_BREAK, $value) === 1 || mb_strlen($value, 'UTF-8') > IdentityProcessor::MAX_LENGTH);
        if ($isText) {
            ActiveSpan::warnOnce('selection:text', sprintf(
                'ctxflow: selection got a string that has a line break or more than %d characters: it is taken as text, so only its hash is sent. Pass key to give these items an id.',
                IdentityProcessor::MAX_LENGTH,
            ));
        }

        return [
            'id' => $isText ? '' : Hash::asId($value),
            'hash' => $isText ? (Hash::textHash($value) ?? '') : '',
            'score' => null,
            'metadata' => '{}',
        ];
    }

    /** The node of a `{node, score}` wrapper (an item with a `node` and no id of its own), else the item. */
    private static function content(mixed $item): mixed
    {
        $node = self::field($item, 'node');
        if (!is_array($node) && !is_object($node)) {
            return $item;
        }
        foreach (self::ID_FIELDS as $field) {
            if (Hash::asId(self::field($item, $field)) !== '') {
                return $item;
            }
        }

        return $node;
    }

    /** @return array{id: string, hash: string, score: float|null, metadata: string} */
    private function describe(mixed $item): array
    {
        if ($this->key === null && self::isScalarId($item)) {
            return self::bare($item);
        }
        $source = self::content($item);
        // Called from an internal function, as `array_map()` does: scalar arguments are coerced, whatever this file is.
        $id = Hash::asId($this->key === null ? $item : (new \ReflectionFunction($this->key))->invoke($item));
        foreach ($this->key === null ? self::ID_FIELDS : [] as $field) {
            if ($id !== '') {
                break;
            }
            $id = Hash::asId(self::field($source, $field));
        }
        // With `key` a bare string is the text of the item: `key` replaces only the id.
        $text = is_string($item) ? $item : null;
        foreach (self::TEXT_FIELDS as $field) {
            if ($text !== null) {
                break;
            }
            $value = self::field($source, $field);
            $text = is_string($value) ? $value : null;
        }
        $hash = $text === null ? '' : (Hash::textHash($text) ?? '');
        $score = self::field($item, 'score');
        $metadata = self::field($source, 'metadata');
        $sourceKeys = [];
        foreach (self::SOURCE_KEYS as $key) {
            $value = Hash::asId(self::field($metadata, $key));
            if ($value !== '') {
                $sourceKeys[$key] = $value;
            }
        }

        return [
            'id' => $id,
            'hash' => $hash,
            'score' => (is_int($score) || is_float($score)) && is_finite($score) ? (float) $score : null,
            'metadata' => json_encode(
                (object) $sourceKeys,
                JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE,
            ),
        ];
    }

    /** An array key (also of an `ArrayAccess` object) or a property of an item, `null` if it has none. */
    private static function field(mixed $item, string $name): mixed
    {
        if (is_array($item) || ($item instanceof \ArrayAccess && isset($item[$name]))) {
            return $item[$name] ?? null;
        }
        if (!is_object($item)) {
            return null;
        }

        // `isset()` also asks the magic methods (for example an Eloquent model).
        return get_object_vars($item)[$name] ?? (isset($item->{$name}) ? $item->{$name} : null);
    }

    /** @phpstan-assert-if-true string|int|float $value */
    private static function isScalarId(mixed $value): bool
    {
        return is_string($value) || is_int($value) || is_float($value);
    }

    /** @phpstan-assert-if-true array<int, mixed> $value */
    private static function isList(mixed $value): bool
    {
        return is_array($value) && array_filter(array_keys($value), is_string(...)) === [];
    }

    /**
     * Run `$read` and warn instead of throwing: a failure of ours never breaks the step of the app.
     *
     * @template T
     * @param \Closure(): T $read
     * @return T|null
     */
    private function safely(\Closure $read): mixed
    {
        try {
            return $read();
        } catch (Throwable $e) {
            ActiveSpan::warnOnce('selection:failed', sprintf(
                'ctxflow: selection %s could not read its items, so they are not sent: %s',
                $this->name,
                $e->getMessage(),
            ));

            return null;
        }
    }

    /**
     * The parallel lists of the items. The scores only when every item has one: a list cannot hold a gap.
     *
     * @param array{non-empty-string, non-empty-string, non-empty-string, non-empty-string} $keys ids, hashes, scores and metadata keys
     * @param list<array{id: string, hash: string, score: float|null, metadata: string}> $items
     * @return array<non-empty-string, list<string>|list<float>>
     */
    private static function lists(array $keys, array $items): array
    {
        $attributes = [
            $keys[0] => array_column($items, 'id'),
            $keys[1] => array_column($items, 'hash'),
            $keys[3] => array_column($items, 'metadata'),
        ];
        $scores = [];
        foreach ($items as $item) {
            if ($item['score'] !== null) {
                $scores[] = $item['score'];
            }
        }
        if ($scores !== [] && count($scores) === count($items)) {
            $attributes[$keys[2]] = $scores;
        }

        return $attributes;
    }
}
