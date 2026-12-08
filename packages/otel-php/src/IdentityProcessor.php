<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ContextInterface;
use OpenTelemetry\Context\ContextKeyInterface;
use OpenTelemetry\SDK\Common\Future\CancellationInterface;
use OpenTelemetry\SDK\Trace\ReadableSpanInterface;
use OpenTelemetry\SDK\Trace\ReadWriteSpanInterface;
use OpenTelemetry\SDK\Trace\SpanProcessorInterface;

/**
 * On span start, copies the keys of `Semconv::BAGGAGE_KEYS` (the identity and pipeline keys) from the baggage of
 * the parent context to the span (sdk-spec 4.2). Never throws: a bad value is dropped, with one warning per key and instance.
 */
final class IdentityProcessor implements SpanProcessorInterface
{
    use LogsMessagesTrait;

    public const MAX_LENGTH = 256;

    /** @var array<string, true> */
    private array $warned = [];

    /** @var ContextKeyInterface<mixed>|null */
    private static ?ContextKeyInterface $titleKey = null;

    /**
     * Process-local context key of the conversation title. It is NOT baggage: baggage travels to other
     * services, and a title may name a person.
     *
     * @internal Used by `Conversation`; not part of the public API.
     *
     * @return ContextKeyInterface<mixed>
     */
    public static function titleKey(): ContextKeyInterface
    {
        return self::$titleKey ??= Context::createKey(Semconv::CONVERSATION_TITLE);
    }

    /** @var ContextKeyInterface<mixed>|null */
    private static ?ContextKeyInterface $pipelineKey = null;

    /**
     * Process-local context key of the enclosing `Pipeline::start()` block: `[id, name, parent]`. It is set whether
     * or not the pipeline goes to the baggage, so the parent of a nested pipeline and the id on `DataWrite::span()`
     * do not depend on the baggage.
     *
     * @internal Used by `Pipeline` and `DataWrite`; not part of the public API.
     *
     * @return ContextKeyInterface<mixed>
     */
    public static function pipelineKey(): ContextKeyInterface
    {
        return self::$pipelineKey ??= Context::createKey('ctxflow.pipeline');
    }

    /**
     * The id, name and parent of the enclosing `Pipeline::start()` block of this process as span attributes,
     * all three from the process-local mark (never from the baggage); empty outside a block.
     *
     * @internal
     * @return array<non-empty-string, string>
     */
    public static function currentPipelineMark(): array
    {
        $mark = Context::getCurrent()->get(self::pipelineKey());
        if (!is_array($mark) || !is_string($mark[0] ?? null) || $mark[0] === '') {
            return [];
        }
        $attributes = [Semconv::PIPELINE_ID => $mark[0]];
        foreach ([Semconv::PIPELINE_NAME => $mark[1] ?? null, Semconv::PIPELINE_PARENT_ID => $mark[2] ?? null] as $key => $value) {
            if (is_string($value)) {
                $attributes[$key] = $value;
            }
        }

        return $attributes;
    }

    /**
     * `$value` trimmed, if it is a string of 1 to 256 characters once trimmed, else null.
     *
     * @internal
     */
    public static function cleanTitle(mixed $value): ?string
    {
        if (!is_string($value)) {
            return null;
        }
        $text = Text::trim($value);

        return $text !== '' && Text::length($text) <= self::MAX_LENGTH ? $text : null;
    }

    public function onStart(ReadWriteSpanInterface $span, ContextInterface $parentContext): void
    {
        $baggage = Baggage::fromContext($parentContext);
        foreach (Semconv::BAGGAGE_KEYS as $key) {
            $text = $baggage->getValue($key);
            if ($text === null) {
                continue;
            }
            if (!is_string($text)) {
                $this->warnOnce($key, self::describe($text), 'not a string');
            } elseif (Text::length($text) > self::MAX_LENGTH) {
                $this->warnOnce($key, $text, 'longer than ' . self::MAX_LENGTH . ' characters');
            } else {
                $this->setMissing($span, $key, $text);
            }
        }
        $this->copyTitle($span, $parentContext);
    }

    /**
     * Set `$key` unless the span has it at start (the mark of a wrapper): the baggage never overwrites it.
     *
     * @param non-empty-string $key
     */
    private function setMissing(ReadWriteSpanInterface $span, string $key, string $value): void
    {
        if ($span->getAttribute($key) === null) {
            $span->setAttribute($key, $value);
        }
    }

    private function copyTitle(ReadWriteSpanInterface $span, ContextInterface $parentContext): void
    {
        $raw = $parentContext->get(self::titleKey());
        if ($raw === null) {
            return;
        }
        $title = self::cleanTitle($raw);
        if ($title !== null) {
            $this->setMissing($span, Semconv::CONVERSATION_TITLE, $title);

            return;
        }
        $size = is_string($raw) ? Text::length($raw) . ' characters' : get_debug_type($raw);
        $this->warnOnce(Semconv::CONVERSATION_TITLE, "<$size>", 'not valid text', 'context');
    }

    private static function describe(mixed $value): string
    {
        return is_scalar($value) ? var_export($value, true) : get_debug_type($value);
    }

    private function warnOnce(string $key, string $value, string $reason, string $source = 'baggage'): void
    {
        if (isset($this->warned[$key])) {
            return;
        }
        $this->warned[$key] = true;
        self::logWarning(sprintf('Ignoring %s %s=%s: %s', $source, $key, mb_substr($value, 0, 64, 'UTF-8'), $reason));
    }

    public function onEnd(ReadableSpanInterface $span): void {}

    public function forceFlush(?CancellationInterface $cancellation = null): bool
    {
        return true;
    }

    public function shutdown(?CancellationInterface $cancellation = null): bool
    {
        return true;
    }
}
