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
     * `$turn` is an int in [0, 2**63-1] or a string of ASCII digits in that range. `$title` is the optional
     * readable title of the conversation: it goes in a process-local context key, never in the baggage. A
     * block with the same conversation id inherits the title of the outer one, one with another id starts
     * without it, and an inner `$title` always wins. The ids must already be trimmed; the title is free text, so
     * it is trimmed here and only an empty one (after trimming) or one longer than 256 characters is rejected.
     *
     * @throws InvalidArgumentException on a bad value; the message starts with the argument name
     */
    public static function start(
        string $conversationId,
        ?string $userId = null,
        ?string $sessionId = null,
        mixed $turn = null,
        ?string $title = null,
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
        $checkedTitle = $title === null ? null : self::title($title);
        $previousId = Baggage::getCurrent()->getValue(Semconv::GEN_AI_CONVERSATION_ID);
        $builder = Baggage::getCurrent()->toBuilder();
        foreach ($values as $key => $value) {
            $builder->set($key, $value);
        }
        $context = $builder->build()->storeInContext(Context::getCurrent());
        if ($checkedTitle !== null) {
            $context = $context->with(IdentityProcessor::titleKey(), $checkedTitle);
        } elseif ($previousId !== $conversationId) {
            // A different conversation does not inherit the title of the outer one.
            $context = $context->with(IdentityProcessor::titleKey(), null);
        }

        return $context->activate();
    }

    /**
     * `$value` trimmed, if it is then non-empty and at most 256 characters, else an exception that starts with `title`.
     *
     * @return non-empty-string
     */
    private static function title(string $value): string
    {
        $title = Text::trim($value);
        if ($title === '') {
            throw new InvalidArgumentException('title must be non-empty after trimming');
        }
        if (Text::length($title) > IdentityProcessor::MAX_LENGTH) {
            throw new InvalidArgumentException('title is longer than ' . IdentityProcessor::MAX_LENGTH . ' characters');
        }

        return $title;
    }

    /**
     * `$value` if it is non-empty, trimmed and at most 256 characters, else an exception that starts with `$name`.
     *
     * @internal Used by `Pipeline` and `Step`; not part of the public API.
     *
     * @return non-empty-string
     */
    public static function text(string $name, string $value): string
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
