<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\Context\Context;

/** A `conversation` span that marks the conversation, with the identity in the baggage by default (sdk-spec 4.3). */
final class Conversation
{
    /**
     * Open the `conversation` span (kind INTERNAL) and make it current; the caller MUST `end()` the returned scope
     * (use `finally`). The span carries `ctxflow.conversation.id` and, when passed, `ctxflow.end_user.id` and
     * `ctxflow.conversation.title`. With `$propagate` (the default) the identity also goes in the baggage, so the
     * identity processor copies it to every span started inside and the baggage propagator carries it to other
     * services; without it the mark is on the `conversation` span alone and the block removes the conversation
     * keys of an outer block from the baggage. `$title` is the optional
     * readable title of the conversation: it goes in a process-local context key, never in the baggage. A
     * block with the same conversation id inherits the title of the outer one, one with another id starts
     * without it, and an inner `$title` always wins. The ids must already be trimmed; the title is free text, so
     * it is trimmed here and only an empty one (after trimming) or one longer than 256 characters is rejected.
     *
     * @throws InvalidArgumentException on a bad value; the message starts with the argument name
     */
    public static function start(
        string $conversationId,
        ?string $endUserId = null,
        ?string $title = null,
        bool $propagate = true,
    ): SpanScope {
        $values = [Semconv::CONVERSATION_ID => self::text('conversationId', $conversationId)];
        if ($endUserId !== null) {
            $values[Semconv::END_USER_ID] = self::text('endUserId', $endUserId);
        }
        $attributes = $values;
        $checkedTitle = $title === null ? null : self::title($title);
        if ($checkedTitle !== null) {
            $attributes[Semconv::CONVERSATION_TITLE] = $checkedTitle;
        }
        $context = Context::getCurrent();
        if (!$propagate) {
            // The block does not inherit the outer conversation: no conversation key below.
            $builder = Baggage::getCurrent()->toBuilder();
            $builder->remove(Semconv::CONVERSATION_ID);
            $builder->remove(Semconv::END_USER_ID);
            $context = $builder->build()->storeInContext($context)->with(IdentityProcessor::titleKey(), null);
        } else {
            $previousId = Baggage::getCurrent()->getValue(Semconv::CONVERSATION_ID);
            $builder = Baggage::getCurrent()->toBuilder();
            foreach ($values as $key => $value) {
                $builder->set($key, $value);
            }
            $context = $builder->build()->storeInContext($context);
            if ($checkedTitle !== null) {
                $context = $context->with(IdentityProcessor::titleKey(), $checkedTitle);
            } elseif ($previousId !== $conversationId) {
                // A different conversation does not inherit the title of the outer one.
                $context = $context->with(IdentityProcessor::titleKey(), null);
            }
        }
        $span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
            ->spanBuilder(Semconv::CONVERSATION_SPAN)
            ->setParent($context)
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttributes($attributes)
            ->startSpan();

        return new SpanScope($span, $span->storeInContext($context)->activate());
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
