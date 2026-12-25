<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ContextInterface;
use OpenTelemetry\Context\ScopeInterface;

/** The conversation mark: `conversation()` marks the spans of its block; it opens no span (sdk-spec 4.3). */
final class Conversation
{
    /**
     * Make the conversation marks current; the caller MUST `detach()` the returned scope (use `finally`). No span is
     * opened. The marks are `ctxflow.conversation.id` and, when passed, `ctxflow.end_user.id` and
     * `ctxflow.conversation.title`; the identity processor copies them to every span started inside, so a turn
     * (`agentTurn()`) or a step opened in the block carries them. The span active at the call gets the same marks,
     * unless it already belongs to another conversation (first mark wins: an enclosing block, or an earlier call with
     * another id). A block that marks no span logs a warning only through `conversation()` (the function), which knows
     * when the block ends; this method returns a bare scope. Without an active span, the first of those spans
     * starts a trace.
     * By default the marks are in a process-local context key only (the spans of this process carry them, the baggage
     * does not) and the block removes the conversation keys of an outer block from the baggage. With `$propagate` the
     * identity also goes in the baggage, so the propagator sends it to other services in plain headers: every
     * downstream service sees it, third parties too.
     * `$title` is the optional readable title of the conversation: it goes in a process-local context key in both
     * modes, never in the baggage, because it is free text that may name a person. A block with the id of the
     * enclosing conversation (the process-local mark, else the baggage) reopens it: it keeps the outer title and end
     * user unless it passes its own. Another id inherits nothing, so no user is attributed to another conversation.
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
        [$outerId, $outerUser] = self::enclosing($context);
        $same = $outerId === $values[Semconv::CONVERSATION_ID];
        if (!isset($values[Semconv::END_USER_ID]) && $same && $outerUser !== null) {
            $values[Semconv::END_USER_ID] = $outerUser;
        }
        $outerTitle = $context->get(IdentityProcessor::titleKey());
        $kept = $checkedTitle ?? ($same && is_string($outerTitle) ? $outerTitle : null);
        // The conversation keys of the baggage around never leak inside; with `$propagate` the marks go in.
        $builder = Baggage::getCurrent()->toBuilder();
        $builder->remove(Semconv::CONVERSATION_ID);
        $builder->remove(Semconv::END_USER_ID);
        if ($propagate) {
            foreach ($values as $key => $value) {
                $builder->set($key, $value);
            }
        }
        $local = $context->get(IdentityProcessor::conversationKey());
        $localId = is_array($local) && is_string($local[Semconv::CONVERSATION_ID] ?? null) ? $local[Semconv::CONVERSATION_ID] : null;
        $use = IdentityProcessor::blockUse(false, $localId, $values[Semconv::CONVERSATION_ID], $context);
        $context = $builder->build()->storeInContext($context)
            ->with(IdentityProcessor::conversationKey(), $values)
            ->with(IdentityProcessor::titleKey(), $kept)
            ->with(IdentityProcessor::useKey(false), $use);
        // The span active now gets the same marks the processor writes on spans started inside (first mark wins).
        if (ActiveSpan::mark(Semconv::CONVERSATION_ID, $values[Semconv::CONVERSATION_ID], IdentityProcessor::conversationMark($context), $outerId)) {
            $use->used = true;
        }

        return $context->activate();
    }

    /**
     * The id of the enclosing conversation: the process-local mark, else the baggage.
     *
     * @internal Used by `Prompt`; not part of the public API.
     */
    public static function currentId(): ?string
    {
        return self::enclosing(Context::getCurrent())[0];
    }

    /**
     * The `[id, end user]` of the conversation around `$context`: the process-local mark, else the baggage.
     *
     * @return array{?string, ?string}
     */
    private static function enclosing(ContextInterface $context): array
    {
        $local = $context->get(IdentityProcessor::conversationKey());
        if (is_array($local) && is_string($local[Semconv::CONVERSATION_ID] ?? null)) {
            $user = $local[Semconv::END_USER_ID] ?? null;

            return [$local[Semconv::CONVERSATION_ID], is_string($user) ? $user : null];
        }
        $baggage = Baggage::fromContext($context);
        $id = $baggage->getValue(Semconv::CONVERSATION_ID);
        $user = $baggage->getValue(Semconv::END_USER_ID);

        return [is_string($id) ? $id : null, is_string($user) ? $user : null];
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
