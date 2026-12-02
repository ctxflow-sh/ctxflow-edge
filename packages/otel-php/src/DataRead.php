<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Trace\Span;

/**
 * Record reads (C7): which records a tool returned, never their content (sdk-spec 4.5).
 *
 * The parameters are `mixed` on purpose: the app declares what it read and an invalid value is
 * left out, never thrown (the same rules as the Python `data_read`, checked by `data-read.json`).
 */
final class DataRead
{
    /**
     * The C7 attributes of a read of `$source` (`'sql'` or `'api'`) that returned the records `$ids`.
     *
     * Ids and versions keep their positions: an entry that is not a string or an int becomes `''`
     * (the core skips it and keeps the rank), and versions are never padded. `[]` if `$source` is
     * empty. An invalid optional value (`$kind`, `$status`, a negative `$rowCount`, a `$title` that
     * is empty or longer than 256 characters once trimmed) is left out.
     *
     * @param mixed $kind `'sql'` or `'api'`
     * @param mixed $source table or endpoint template, a non-empty string
     * @param mixed $ids list of string|int ids
     * @param mixed $versions list of string|int versions, same order as the ids, or null
     * @param mixed $status `'OK'`, `'EMPTY'`, `'DENIED'` or `'ERROR'`
     * @param mixed $rowCount int >= 0
     * @param mixed $truncated bool
     * @param mixed $title readable title of the record
     * @return array<non-empty-string, string|int|bool|list<string>>
     */
    public static function attributes(
        mixed $kind,
        mixed $source,
        mixed $ids,
        mixed $versions = null,
        mixed $status = null,
        mixed $rowCount = null,
        mixed $truncated = null,
        mixed $title = null,
    ): array {
        if (!is_string($source) || $source === '') {
            return [];
        }
        $attributes = [];
        if ($kind === Semconv::DATA_KIND_SQL || $kind === Semconv::DATA_KIND_API) {
            $attributes[Semconv::DATA_KIND] = $kind;
        }
        $attributes[Semconv::DATA_SOURCE] = $source;
        $attributes[Semconv::DATA_RECORD_IDS] = self::ids($ids);
        if ($versions !== null) {
            $attributes[Semconv::DATA_RECORD_VERSIONS] = self::ids($versions);
        }
        if (in_array($status, [Semconv::DATA_STATUS_OK, Semconv::DATA_STATUS_EMPTY, Semconv::DATA_STATUS_DENIED, Semconv::DATA_STATUS_ERROR], true)) {
            $attributes[Semconv::DATA_STATUS] = $status;
        }
        if (is_int($rowCount) && $rowCount >= 0) {
            $attributes[Semconv::DATA_ROW_COUNT] = $rowCount;
        }
        if (is_bool($truncated)) {
            $attributes[Semconv::DATA_TRUNCATED] = $truncated;
        }
        $clean = IdentityProcessor::cleanTitle($title);
        if ($clean !== null) {
            $attributes[Semconv::SOURCE_TITLE] = $clean;
        }

        return $attributes;
    }

    /**
     * Write `attributes(...)` on the current span (call it inside the tool). No recording span, no effect.
     *
     * @param mixed $kind see `attributes()`
     * @param mixed $source
     * @param mixed $ids
     * @param mixed $versions
     * @param mixed $status
     * @param mixed $rowCount
     * @param mixed $truncated
     * @param mixed $title
     */
    public static function declare(
        mixed $kind,
        mixed $source,
        mixed $ids,
        mixed $versions = null,
        mixed $status = null,
        mixed $rowCount = null,
        mixed $truncated = null,
        mixed $title = null,
    ): void {
        $span = Span::getCurrent();
        if (!$span->isRecording()) {
            return;
        }
        $span->setAttributes(self::attributes($kind, $source, $ids, $versions, $status, $rowCount, $truncated, $title));
    }

    /**
     * An id as the app declares it: a string as it is, an int as its decimal digits, anything else `''`.
     *
     * @internal Shared with `DataWrite`; not part of the public API.
     *
     * @return list<string>
     */
    public static function ids(mixed $values): array
    {
        if (!is_array($values) || !array_is_list($values)) {
            return [];
        }

        return array_map(
            static fn(mixed $value): string => is_string($value) ? $value : (is_int($value) ? (string) $value : ''),
            $values,
        );
    }
}
