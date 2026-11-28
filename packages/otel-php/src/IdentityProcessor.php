<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\Context\ContextInterface;
use OpenTelemetry\SDK\Common\Future\CancellationInterface;
use OpenTelemetry\SDK\Trace\ReadableSpanInterface;
use OpenTelemetry\SDK\Trace\ReadWriteSpanInterface;
use OpenTelemetry\SDK\Trace\SpanProcessorInterface;

/**
 * On span start, copies the identity keys from the baggage of the parent context to the span
 * (sdk-spec 4.2). Never throws: a bad value is dropped, with one warning per key and instance.
 */
final class IdentityProcessor implements SpanProcessorInterface
{
    use LogsMessagesTrait;

    public const MAX_LENGTH = 256;
    private const INT64_MAX = '9223372036854775807';

    /** @var array<string, true> */
    private array $warned = [];

    /** Whether `$value` is a string of ASCII digits (at most 256) in [0, 2^63 - 1]. */
    public static function isTurnString(string $value): bool
    {
        if (strlen($value) > self::MAX_LENGTH || preg_match('/^[0-9]+$/D', $value) !== 1) {
            return false;
        }
        $digits = ltrim($value, '0');

        return strlen($digits) < 19 || (strlen($digits) === 19 && strcmp($digits, self::INT64_MAX) <= 0);
    }

    public function onStart(ReadWriteSpanInterface $span, ContextInterface $parentContext): void
    {
        $baggage = Baggage::fromContext($parentContext);
        foreach ([Semconv::SESSION_ID, Semconv::GEN_AI_CONVERSATION_ID, Semconv::USER_ID] as $key) {
            $text = $baggage->getValue($key);
            if ($text === null) {
                continue;
            }
            if (!is_string($text)) {
                $this->warnOnce($key, self::describe($text), 'not a string');
            } elseif (Text::length($text) > self::MAX_LENGTH) {
                $this->warnOnce($key, $text, 'longer than ' . self::MAX_LENGTH . ' characters');
            } else {
                $span->setAttribute($key, $text);
            }
        }
        $raw = $baggage->getValue(Semconv::TURN);
        if ($raw !== null) {
            $text = is_int($raw) ? (string) $raw : $raw; // a real int is fine; a bool or a float is not
            if (is_string($text) && self::isTurnString($text)) {
                $span->setAttribute(Semconv::TURN, (int) $text);
            } else {
                $this->warnOnce(Semconv::TURN, self::describe($raw), 'not an integer in [0, 2**63-1]');
            }
        }
    }

    private static function describe(mixed $value): string
    {
        return is_scalar($value) ? var_export($value, true) : get_debug_type($value);
    }

    private function warnOnce(string $key, string $value, string $reason): void
    {
        if (isset($this->warned[$key])) {
            return;
        }
        $this->warned[$key] = true;
        self::logWarning(sprintf('Ignoring baggage %s=%s: %s', $key, mb_substr($value, 0, 64, 'UTF-8'), $reason));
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
