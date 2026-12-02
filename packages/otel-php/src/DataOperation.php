<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Trace\Span;

/**
 * What a tool or a call does to the client system (C7): `read`, `write`, `update` or `delete` (sdk-spec 4.7).
 *
 * The parameter is `mixed` on purpose: an invalid value is left out, never thrown (the same rules
 * as the Python `data_operation`, checked by `data-operation.json`).
 */
final class DataOperation
{
    /**
     * The C7 attribute of a declared operation; `[]` if it is not `read`, `write`, `update` or `delete`.
     *
     * @param mixed $operation `'read'`, `'write'`, `'update'` or `'delete'`
     * @return array<non-empty-string, string>
     */
    public static function attributes(mixed $operation): array
    {
        if (in_array($operation, [Semconv::DATA_OPERATION_READ, Semconv::DATA_OPERATION_WRITE, Semconv::DATA_OPERATION_UPDATE, Semconv::DATA_OPERATION_DELETE], true)) {
            return [Semconv::DATA_OPERATION => $operation];
        }

        return [];
    }

    /**
     * Write `attributes(...)` on the current span (the tool or the call). No recording span, no effect.
     *
     * @param mixed $operation see `attributes()`
     */
    public static function declare(mixed $operation): void
    {
        $span = Span::getCurrent();
        if (!$span->isRecording()) {
            return;
        }
        $span->setAttributes(self::attributes($operation));
    }
}
