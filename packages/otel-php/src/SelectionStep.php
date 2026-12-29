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
    /** LF, CR, VT, FF, FS, GS, RS, NEL, U+2028 and U+2029, as bytes so that invalid UTF-8 is still read. */
    private const LINE_BREAK = '/[\n\r\x0B\x0C\x1C-\x1E]|\xC2\x85|\xE2\x80[\xA8\xA9]/';

    /** The largest whole number that every SDK holds exactly. */
    private const MAX_WHOLE = 9007199254740991;

    /** An entry that cannot be read keeps its place in the lists. */
    private const UNREADABLE = ['id' => '', 'hash' => '', 'score' => null, 'metadata' => '{}'];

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

    /** @var array<array{id: string, hash: string, score: float|null, metadata: string}> received items by text hash */
    private array $byHash = [];

    /** @var list<array{id: string, hash: string, score: float|null, metadata: string}> */
    private array $kept = [];

    /** Whether the step received items and no bare string or number among them. */
    private bool $receivedObjects = false;

    /** A value was received and is not a list of items: an unmatched string may be its text. */
    private bool $unread = false;

    private bool $declared = false;
    private bool $notList = false;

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
        foreach ($kept as $entry) {
            $this->kept[] = $this->safely(fn(): array => $this->passed($entry));
        }
    }

    /**
     * Write what was kept, once the step is done without an error.
     *
     * @internal Used by `Selection`.
     */
    public function finish(): void
    {
        if (!$this->declared || $this->notList) {
            ActiveSpan::warnOnce('selection:kept', sprintf(
                'ctxflow: selection %s did not say what it kept (no list was returned or passed to keep()), so no item ids are sent. A step that returns more than its items: use Selection::span() and keep().',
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
            $this->unread = $items !== null;
            ActiveSpan::warnOnce('selection:input', sprintf(
                'ctxflow: selection %s received %s, not a list of items, so no input items are sent. A step that returns more than its items: use Selection::span() and keep().',
                $this->name,
                get_debug_type($items),
            ));

            return [];
        }

        $this->receivedObjects = $items !== []
            && array_filter($items, static fn(mixed $item): bool => self::isScalarId(self::member($item))) === [];

        $described = [];
        foreach ($items as $item) {
            $described[] = $this->safely(function () use ($item): array {
                // Read on its own: an item that cannot be read is still found by `keep()`, as an empty entry.
                $entry = $this->safely(fn(): array => $this->describe($item));
                $member = self::member($item);
                if (self::isScalarId($member)) {
                    $this->byScalar[self::scalarKey($member)] = $entry;
                }
                if ($entry['id'] !== '') {
                    $this->byId[$entry['id']] = $entry;
                }
                if ($entry['hash'] !== '') {
                    $this->byHash[$entry['hash']] = $entry;
                }

                return $entry;
            });
        }

        return self::lists(self::INPUT_KEYS, $described);
    }

    /**
     * A received scalar or the id of a received item stands for that item. After receiving objects, another string
     * stands for the item with that text and never leaves as an id, and a number is an id. The same for a string, without
     * `$key`, when what was received could not be read. Otherwise it is an item like the received ones.
     *
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private function passed(mixed $entry): array
    {
        // A pair is its first member plus a score.
        return self::withPairScore($this->matched(self::member($entry), $entry), $entry);
    }

    /**
     * `$item` is what `$entry` is read from; `$key` receives `$entry`, as the app gave it.
     *
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private function matched(mixed $item, mixed $entry): array
    {
        if (!self::isScalarId($item)) {
            return $this->read($item, $entry);
        }
        $match = $this->byScalar[self::scalarKey($item)] ?? $this->byId[self::id($item)] ?? null;
        if ($match !== null) {
            return $match;
        }
        $mayBeText = $this->receivedObjects || ($this->unread && $this->key === null && is_string($item));
        if (!$mayBeText) {
            return $this->read($item, $entry);
        }
        if (!is_string($item)) {
            return self::bare($item);
        }
        $hash = Hash::textHash($item) ?? '';

        return $this->byHash[$hash] ?? ['id' => '', 'hash' => $hash, 'score' => null, 'metadata' => '{}'];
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
            'id' => $isText ? '' : self::id($value),
            'hash' => $isText ? (Hash::textHash($value) ?? '') : '',
            'score' => null,
            'metadata' => '{}',
        ];
    }

    /**
     * The exact key of a received bare value. A float goes by its bytes: its text depends on the `precision`
     * setting, and casting `NAN` to text warns.
     */
    private static function scalarKey(string|int|float $value): string
    {
        return get_debug_type($value) . ':' . (is_float($value) ? bin2hex(pack('E', $value)) : $value);
    }

    /** An id as `Hash::asId()` gives it, and a whole float as its integer: `2.0` is `'2'`. */
    private static function id(mixed $value): string
    {
        if (is_float($value) && floor($value) === $value && abs($value) <= self::MAX_WHOLE) {
            return (string) (int) $value;
        }

        return Hash::asId($value);
    }

    /** A source key as text: a string, or a number. */
    private static function text(mixed $value): string
    {
        $id = self::id($value);

        return $id === '' && is_float($value) && is_finite($value) ? json_encode($value, JSON_THROW_ON_ERROR) : $id;
    }

    /** The node of a `{node, score}` wrapper, else the item. */
    private static function content(mixed $item): mixed
    {
        $node = self::field($item, 'node');

        return is_object($node) || (is_array($node) && !self::isPlainList($node)) ? $node : $item;
    }

    /** @return array{id: string, hash: string, score: float|null, metadata: string} */
    private function describe(mixed $item): array
    {
        return self::withPairScore($this->read(self::member($item), $item), $item);
    }

    /**
     * A pair takes its score from its second member.
     *
     * @param array{id: string, hash: string, score: float|null, metadata: string} $described
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private static function withPairScore(array $described, mixed $entry): array
    {
        if (self::isPair($entry)) {
            $described['score'] = self::score($entry[1]);
        }

        return $described;
    }

    /**
     * Read `$item`; `$key` receives `$entry`, the entry as the app gave it.
     *
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private function read(mixed $item, mixed $entry): array
    {
        if ($item === null || is_bool($item)) {
            return self::UNREADABLE;
        }
        if ($this->key === null && self::isScalarId($item)) {
            return self::bare($item);
        }
        $source = self::content($item);
        // Called from an internal function, as `array_map()` does: scalar arguments are coerced, whatever this file is.
        $id = self::id($this->key === null ? $item : (new \ReflectionFunction($this->key))->invoke($entry));
        foreach ($this->key === null ? self::ID_FIELDS : [] as $field) {
            if ($id !== '') {
                break;
            }
            $id = self::id(self::field($source, $field));
        }
        // With `key` a bare string is the text of the item: `key` replaces only the id. A blank field is no text.
        $hash = is_string($item) ? Hash::textHash($item) : null;
        foreach (self::TEXT_FIELDS as $field) {
            if ($hash !== null) {
                break;
            }
            $value = self::field($source, $field);
            $hash = is_string($value) ? Hash::textHash($value) : null;
        }
        $metadata = self::field($source, 'metadata');
        $sourceKeys = [];
        foreach (self::SOURCE_KEYS as $key) {
            $value = self::text(self::field($metadata, $key));
            if ($value !== '') {
                $sourceKeys[$key] = $value;
            }
        }

        return [
            'id' => $id,
            'hash' => $hash ?? '',
            'score' => self::score(self::field($item, 'score')),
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

    private static function score(mixed $value): ?float
    {
        return (is_int($value) || is_float($value)) && is_finite($value) ? (float) $value : null;
    }

    /**
     * A `[document, score]` pair, as LangChain's `similaritySearchWithScore` returns: an item.
     *
     * @phpstan-assert-if-true array{mixed, int|float} $entry
     */
    private static function isPair(mixed $entry): bool
    {
        return is_array($entry) && count($entry) === 2 && array_is_list($entry)
            && (is_int($entry[1]) || is_float($entry[1])) && !self::isPlainList($entry[0]);
    }

    /** What an entry is read from: the document of a pair, else the entry. */
    private static function member(mixed $entry): mixed
    {
        return self::isPair($entry) ? $entry[0] : $entry;
    }

    /** An empty array or one with keys 0, 1, ...: in PHP an array with other keys is an item. */
    private static function isPlainList(mixed $value): bool
    {
        return is_array($value) && array_is_list($value);
    }

    /** @phpstan-assert-if-true string|int|float $value */
    private static function isScalarId(mixed $value): bool
    {
        return is_string($value) || is_int($value) || is_float($value);
    }

    /** @phpstan-assert-if-true array<int, mixed> $value */
    private static function isList(mixed $value): bool
    {
        return is_array($value)
            && array_filter(array_keys($value), is_string(...)) === []
            // One pair of an object and its score is not a list of items.
            && !(self::isPair($value) && (is_array($value[0]) || is_object($value[0])))
            // A list among the entries, other than a pair: the value holds more than items.
            && array_filter($value, static fn(mixed $e): bool => self::isPlainList($e) && !self::isPair($e)) === [];
    }

    /**
     * Read one entry, and warn instead of throwing: a failure of ours never breaks the step of the app.
     *
     * @param \Closure(): array{id: string, hash: string, score: float|null, metadata: string} $read
     * @return array{id: string, hash: string, score: float|null, metadata: string}
     */
    private function safely(\Closure $read): array
    {
        try {
            return $read();
        } catch (Throwable $e) {
            ActiveSpan::warnOnce('selection:failed', sprintf(
                'ctxflow: selection %s could not read an item, so it is sent with no id and no hash: %s',
                $this->name,
                $e->getMessage(),
            ));

            return self::UNREADABLE;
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
