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
 * the parent context to the span (sdk-spec 4.2), then the process-local marks of the
 * enclosing `conversation()` and `pipeline()` blocks (each replaces the keys of its kind as a whole), and the name
 * and version of the enclosing `prompt()` block, and, on an `ingest.parse` span, the time of the enclosing
 * `sourceModifiedAt()` block. Never throws: a bad value is dropped, with one warning per key and instance.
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
    private static ?ContextKeyInterface $conversationKey = null;

    /**
     * Process-local context key of the conversation marks of a `conversation()` block (always set): an array of
     * `ctxflow.conversation.id` / `ctxflow.end_user.id`. The processor copies it to every span started inside; it is
     * never in the baggage, so it does not cross a service boundary.
     *
     * @internal Used by `Conversation`; not part of the public API.
     *
     * @return ContextKeyInterface<mixed>
     */
    public static function conversationKey(): ContextKeyInterface
    {
        return self::$conversationKey ??= Context::createKey('ctxflow.conversation');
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
     * @param ContextInterface|null $context the context to read (default: the current one)
     * @return array<non-empty-string, string>
     */
    public static function currentPipelineMark(?ContextInterface $context = null): array
    {
        $mark = ($context ?? Context::getCurrent())->get(self::pipelineKey());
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

    /** @var ContextKeyInterface<mixed>|null */
    private static ?ContextKeyInterface $promptKey = null;

    /**
     * Process-local context key of the enclosing `prompt()` block: its `PromptMark`. Never in the baggage.
     *
     * @internal Used by `Prompt`; not part of the public API.
     *
     * @return ContextKeyInterface<mixed>
     */
    public static function promptKey(): ContextKeyInterface
    {
        return self::$promptKey ??= Context::createKey('ctxflow.prompt');
    }

    /** @var ContextKeyInterface<mixed>|null */
    private static ?ContextKeyInterface $sourceModifiedAtKey = null;

    /**
     * Process-local context key of the value of the enclosing `sourceModifiedAt()` block, as given.
     *
     * @internal Used by `SourceModifiedAt`; not part of the public API.
     *
     * @return ContextKeyInterface<mixed>
     */
    public static function sourceModifiedAtKey(): ContextKeyInterface
    {
        return self::$sourceModifiedAtKey ??= Context::createKey(Semconv::SOURCE_MODIFIED_AT);
    }

    /** @var ContextKeyInterface<mixed>|null */
    private static ?ContextKeyInterface $conversationUseKey = null;

    /** @var ContextKeyInterface<mixed>|null */
    private static ?ContextKeyInterface $pipelineUseKey = null;

    /**
     * Process-local context key of the `MarkUse` of the innermost `conversation()` block (`$pipeline` false) or
     * `Pipeline::start()` block without a step (`$pipeline` true).
     *
     * @internal Used by `Conversation` and `Pipeline`; not part of the public API.
     *
     * @return ContextKeyInterface<mixed>
     */
    public static function useKey(bool $pipeline): ContextKeyInterface
    {
        return $pipeline
            ? self::$pipelineUseKey ??= Context::createKey('ctxflow.pipeline.use')
            : self::$conversationUseKey ??= Context::createKey('ctxflow.conversation.use');
    }

    /**
     * The `MarkUse` for a block with id `$id` in `$context`: the one of the enclosing local block when that block has
     * the same id (a reopen), so a span marked inside either counts for both.
     *
     * @internal Used by `Conversation` and `Pipeline`; not part of the public API.
     */
    public static function blockUse(bool $pipeline, ?string $outerId, string $id, ContextInterface $context): MarkUse
    {
        $outer = $context->get(self::useKey($pipeline));

        return $outer instanceof MarkUse && $outerId === $id ? $outer : new MarkUse();
    }

    private static function touch(ContextInterface $context, bool $pipeline): void
    {
        $use = $context->get(self::useKey($pipeline));
        if ($use instanceof MarkUse) {
            $use->used = true;
        }
    }

    /**
     * What the local conversation mark of `$context` puts on a span: the id, the end user and the title (when valid);
     * empty outside a `conversation()` block.
     *
     * @internal
     * @return array<non-empty-string, string>
     */
    public static function conversationMark(ContextInterface $context): array
    {
        $local = $context->get(self::conversationKey());
        if (!is_array($local) || !is_string($local[Semconv::CONVERSATION_ID] ?? null)) {
            return [];
        }
        $marks = [];
        foreach ([Semconv::CONVERSATION_ID, Semconv::END_USER_ID] as $key) {
            if (is_string($local[$key] ?? null)) {
                $marks[$key] = $local[$key];
            }
        }
        $title = self::cleanTitle($context->get(self::titleKey()));
        if ($title !== null) {
            $marks[Semconv::CONVERSATION_TITLE] = $title;
        }

        return $marks;
    }

    /**
     * `$value` trimmed, if it is a string that is not empty once trimmed, else null.
     *
     * @internal
     */
    public static function cleanTitle(mixed $value): ?string
    {
        if (!is_string($value)) {
            return null;
        }
        $text = Text::trim($value);

        return $text !== '' ? $text : null;
    }

    public function onStart(ReadWriteSpanInterface $span, ContextInterface $parentContext): void
    {
        $baggage = Baggage::fromContext($parentContext);
        /** @var array<non-empty-string, string> $attributes */
        $attributes = [];
        foreach (Semconv::BAGGAGE_KEYS as $key) {
            $text = $baggage->getValue($key);
            if ($text === null) {
                continue;
            }
            if (!is_string($text)) {
                $this->warnOnce($key, self::describe($text), 'not a string');
            } else {
                $attributes[$key] = $text;
            }
        }
        self::overlayLocalMarks($parentContext, $attributes);
        foreach ($attributes as $key => $value) {
            $this->setMissing($span, $key, $value);
        }
        $this->copyTitle($span, $parentContext);
        $this->copyPrompt($span, $parentContext);
        $this->copySourceModifiedAt($span, $parentContext);
    }

    private function copySourceModifiedAt(ReadWriteSpanInterface $span, ContextInterface $parentContext): void
    {
        if ($span->getName() !== Semconv::INGEST_PARSE_SPAN || $span->getAttribute(Semconv::SOURCE_MODIFIED_AT) !== null) {
            return;
        }
        foreach (SourceModifiedAt::attributes($parentContext->get(self::sourceModifiedAtKey())) as $key => $value) {
            $span->setAttribute($key, $value);
        }
    }

    private function copyPrompt(ReadWriteSpanInterface $span, ContextInterface $parentContext): void
    {
        $prompt = $parentContext->get(self::promptKey());
        $mark = $prompt instanceof PromptMark ? $prompt->live() : null;
        if ($mark === null) {
            return;
        }
        $this->setMissing($span, Semconv::PROMPT_NAME, $mark->name);
        if ($mark->version !== null) {
            $this->setMissing($span, Semconv::PROMPT_VERSION, $mark->version);
        }
    }

    /**
     * Put the process-local marks over `$attributes` (the values from the baggage): the conversation mark, which
     * replaces both conversation keys as a whole, and the pipeline mark, which replaces the three pipeline keys as a whole (a key it
     * lacks is not taken from the baggage).
     *
     * @param array<non-empty-string, string> $attributes
     */
    private static function overlayLocalMarks(ContextInterface $parentContext, array &$attributes): void
    {
        $conversation = $parentContext->get(self::conversationKey());
        if (is_array($conversation) && is_string($conversation[Semconv::CONVERSATION_ID] ?? null)) {
            unset($attributes[Semconv::CONVERSATION_ID], $attributes[Semconv::END_USER_ID]);
            foreach ([Semconv::CONVERSATION_ID, Semconv::END_USER_ID] as $key) {
                if (is_string($conversation[$key] ?? null)) {
                    $attributes[$key] = $conversation[$key];
                }
            }
            self::touch($parentContext, false);
        }
        $pipeline = self::currentPipelineMark($parentContext);
        if ($pipeline !== []) {
            foreach ([Semconv::PIPELINE_ID, Semconv::PIPELINE_NAME, Semconv::PIPELINE_PARENT_ID] as $key) {
                unset($attributes[$key]);
            }
            $attributes = $pipeline + $attributes;
            self::touch($parentContext, true);
        }
    }

    /**
     * Set `$key` unless the span has it at start (the mark of a wrapper): the baggage never overwrites it.
     *
     * @param non-empty-string $key
     */
    private function setMissing(ReadWriteSpanInterface $span, string $key, string|int $value): void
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
