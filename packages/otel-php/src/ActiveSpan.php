<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Trace\Span;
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

    /**
     * Record `$error` on the current span (exception event, ERROR status) if there is a recording one; else nothing.
     * For blocks that open no span (`conversation()`, `pipeline()` without a step).
     */
    public static function recordError(Throwable $error): void
    {
        $span = Span::getCurrent();
        if ($span->isRecording()) {
            $span->recordException($error);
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
}
