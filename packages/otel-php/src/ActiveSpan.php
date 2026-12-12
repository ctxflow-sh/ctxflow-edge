<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\StatusCode;
use Throwable;

/**
 * Write attributes on the current span, with one warning per helper when there is none to write on.
 *
 * @internal Shared by `DataRead` and `DataOperation`; not part of the public API.
 */
final class ActiveSpan
{
    use LogsMessagesTrait;

    /** @var array<string, true> */
    private static array $warned = [];

    /** @var array<string, true> */
    private static array $unmarkedWarned = [];

    /** @var array<string, \WeakMap<SpanInterface, string>> */
    private static array $owners = [];

    /**
     * Record `$error` on `$span` (default: the current span) if it is recording (exception event, ERROR status);
     * else nothing. For blocks that open no span (`conversation()`, `pipeline()` without a step), which pass the span
     * that was active when they started. `$eventAttributes` go on the exception event only, not on the span.
     *
     * @param array<non-empty-string, string> $eventAttributes
     */
    public static function recordError(Throwable $error, ?SpanInterface $span = null, array $eventAttributes = []): void
    {
        $span ??= Span::getCurrent();
        if ($span->isRecording()) {
            $span->recordException($error, $eventAttributes);
            $span->setStatus(StatusCode::STATUS_ERROR, $error->getMessage());
        }
    }

    /**
     * Set `$attributes` on the current span. With no active span, or one that is not recording (for
     * example after `$span->end()`), nothing is written and the SDK log warns once per `$helper`.
     *
     * @param array<non-empty-string, string|int|bool|list<string>> $attributes
     */
    public static function set(string $helper, array $attributes): void
    {
        $span = Span::getCurrent();
        if (!$span->isRecording()) {
            if (!isset(self::$warned[$helper])) {
                self::$warned[$helper] = true;
                $why = $span->getContext()->isValid()
                    ? 'the active span is not recording (it ended or was sampled out)'
                    : 'there is no active span';
                self::logWarning(sprintf(
                    "ctxflow: %s wrote nothing because %s. Call it inside the tool's execution, before the span ends.",
                    $helper,
                    $why,
                ));
            }

            return;
        }
        $span->setAttributes($attributes);
    }

    /**
     * Write `$attributes` on the current span if it records and no other set of `$kind` owns it. First mark wins:
     * nothing is written when `$enclosing` (the id of the block around the call) is another id, or when this method
     * already marked the span for another `$owner` of the same `$kind`. The same `$owner` writes again. Returns
     * whether a span was active (it may be one that does not record, for example sampled out), written or not.
     *
     * @param array<non-empty-string, string> $attributes
     */
    public static function mark(string $kind, string $owner, array $attributes, ?string $enclosing = null): bool
    {
        $span = Span::getCurrent();
        if (!$span->getContext()->isValid()) {
            return false;
        }
        if (!$span->isRecording()) {
            return true;
        }
        $owners = self::$owners[$kind] ?? null;
        if ($owners === null) {
            /** @var \WeakMap<SpanInterface, string> $owners */
            $owners = new \WeakMap();
            self::$owners[$kind] = $owners;
        }
        if (($enclosing === null || $enclosing === $owner) && ($owners[$span] ?? $owner) === $owner) {
            $owners[$span] = $owner;
            $span->setAttributes($attributes);
        }

        return true;
    }

    /**
     * Forget which helpers already warned (each warning is once per process).
     *
     * @internal For tests.
     */
    public static function resetUnmarkedWarnings(): void
    {
        self::$unmarkedWarned = [];
    }

    /** One SDK log warning per `$key` and process. */
    public static function warnOnce(string $key, string $message): void
    {
        if (isset(self::$unmarkedWarned[$key])) {
            return;
        }
        self::$unmarkedWarned[$key] = true;
        self::logWarning($message);
    }

    /** One SDK log warning per `$helper` and process: its block marked no span. */
    public static function warnUnmarked(string $helper): void
    {
        self::warnOnce($helper, sprintf(
            'ctxflow: %s marked no span: no span was active when it started and none started inside it. Call it where a span is active, or open a span inside the block.',
            $helper,
        ));
    }
}
