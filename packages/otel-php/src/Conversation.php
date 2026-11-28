<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ScopeInterface;

/** Puts the identity keys in the baggage for a block of code (sdk-spec 4.3). */
final class Conversation
{
    /**
     * Open a scope with the identity in the baggage; the caller MUST `detach()` it (use `finally`).
     * `$turn` is an int in [0, 2**63-1] or a string of ASCII digits in that range.
     *
     * @throws InvalidArgumentException on a bad value; the message starts with the argument name
     */
    public static function start(
        string $conversationId,
        ?string $userId = null,
        ?string $sessionId = null,
        mixed $turn = null,
    ): ScopeInterface {
        $values = [Semconv::GEN_AI_CONVERSATION_ID => self::text('conversationId', $conversationId)];
        if ($userId !== null) {
            $values[Semconv::USER_ID] = self::text('userId', $userId);
        }
        if ($sessionId !== null) {
            $values[Semconv::SESSION_ID] = self::text('sessionId', $sessionId);
        }
        if ($turn !== null) {
            $text = is_int($turn) && $turn >= 0 ? (string) $turn : $turn;
            if (!is_string($text) || !IdentityProcessor::isTurnString($text)) {
                throw new InvalidArgumentException('turn must be an int in [0, 2**63-1]');
            }
            $values[Semconv::TURN] = $text;
        }
        $builder = Baggage::getCurrent()->toBuilder();
        foreach ($values as $key => $value) {
            $builder->set($key, $value);
        }

        return $builder->build()->storeInContext(Context::getCurrent())->activate();
    }

    private static function text(string $name, string $value): string
    {
        if ($value === '' || $value !== Text::trim($value)) {
            throw new InvalidArgumentException("$name must be non-empty, without leading or trailing whitespace");
        }
        if (Text::length($value) > IdentityProcessor::MAX_LENGTH) {
            throw new InvalidArgumentException("$name is longer than " . IdentityProcessor::MAX_LENGTH . ' characters');
        }

        return $value;
    }
}
