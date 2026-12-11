<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ScopeInterface;

/** The conversation mark: `conversation()` marks the spans of its block; it opens no span (sdk-spec 4.3). */
final class Conversation
{
    /**
     * Make the conversation marks current; the caller MUST `detach()` the returned scope (use `finally`). No span is
     * opened. The marks are `ctxflow.conversation.id` and, when passed, `ctxflow.end_user.id` and
     * `ctxflow.conversation.title`; the identity processor copies them to every span started inside, so a turn
     * (`agentTurn()`) or a step opened in the block carries them. Without an active span, the first of those spans
     * starts a trace.
     * By default the marks are in a process-local context key only (the spans of this process carry them, the baggage
     * does not) and the block removes the conversation keys of an outer block from the baggage. With `$propagate` the
     * identity also goes in the baggage, so the propagator sends it to other services in plain headers: every
     * downstream service sees it, third parties too.
     * `$title` is the optional readable title of the conversation: it goes in a process-local context key in both
     * modes, never in the baggage, because it is free text that may name a person. A block with the same conversation
     * id inherits the title of the outer one, one with another id starts without it, and an inner `$title` always wins.
     * The ids must already be trimmed; the title is free text, so it is trimmed here and only an empty one (after
     * trimming) or one longer than 256 characters is rejected.
     *
     * @throws InvalidArgumentException on a bad value; the message starts with the argument name
     */
    public static function start(
        string $conversationId,
        ?string $endUserId = null,
        ?string $title = null,
        bool $propagate = false,
    ): ScopeInterface {
        $values = [Semconv::CONVERSATION_ID => self::text('conversationId', $conversationId)];
        if ($endUserId !== null) {
            $values[Semconv::END_USER_ID] = self::text('endUserId', $endUserId);
        }
        $checkedTitle = $title === null ? null : self::title($title);
        $context = Context::getCurrent();
        $builder = Baggage::getCurrent()->toBuilder();
        if (!$propagate) {
            // The block does not inherit the outer conversation: no conversation key in the baggage, the marks are local.
            $builder->remove(Semconv::CONVERSATION_ID);
            $builder->remove(Semconv::END_USER_ID);
            $context = $builder->build()->storeInContext($context)
                ->with(IdentityProcessor::conversationKey(), $values)
                ->with(IdentityProcessor::titleKey(), $checkedTitle);
        } else {
            $previousId = Baggage::getCurrent()->getValue(Semconv::CONVERSATION_ID);
            foreach ($values as $key => $value) {
                $builder->set($key, $value);
            }
            // The baggage carries the marks now: a local mark of an outer block must not hide them.
            $context = $builder->build()->storeInContext($context)->with(IdentityProcessor::conversationKey(), null);
            if ($checkedTitle !== null) {
                $context = $context->with(IdentityProcessor::titleKey(), $checkedTitle);
            } elseif ($previousId !== $conversationId) {
                // A different conversation does not inherit the title of the outer one.
                $context = $context->with(IdentityProcessor::titleKey(), null);
            }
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
     * @internal Used by `Pipeline`; not part of the public API.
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
