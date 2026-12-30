<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use DateTimeImmutable;
use DateTimeInterface;
use DateTimeZone;
use OpenTelemetry\Context\Context;

/**
 * `ctxflow.source_modified_at`: when the document read by an `ingest.parse` span changed in its source system.
 */
final class SourceModifiedAt
{
    private const RFC3339 = '/^(\d{4})-(\d{2})-(\d{2})T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/D';

    /**
     * The attribute of `$value`, for a span you write yourself: a `DateTimeInterface` or an RFC 3339 string with
     * offset. Empty when it is null (not known), and when it cannot be used, with one warning per process.
     *
     * @return array<non-empty-string, string>
     */
    public static function attributes(mixed $value): array
    {
        if ($value === null) {
            return [];
        }
        $moment = self::rfc3339($value);
        if ($moment !== null) {
            return [Semconv::SOURCE_MODIFIED_AT => $moment];
        }
        ActiveSpan::warnOnce(Semconv::SOURCE_MODIFIED_AT, sprintf(
            'ctxflow: ignoring %s (%s): the value cannot be used (expected a DateTimeInterface or a string like 2026-01-02T03:04:05Z)',
            Semconv::SOURCE_MODIFIED_AT,
            get_debug_type($value),
        ));

        return [];
    }

    /**
     * Run `$block` so that every `ingest.parse` span started inside carries `$value` (see `attributes()`), and return
     * what it returns.
     *
     * @template T
     * @param callable(): T $block
     * @return T
     */
    public static function run(mixed $value, callable $block): mixed
    {
        $scope = Context::getCurrent()->with(IdentityProcessor::sourceModifiedAtKey(), $value)->activate();
        try {
            return $block();
        } finally {
            $scope->detach();
        }
    }

    /** `$value` as RFC 3339 with offset, if it is a date or such a string, else null. */
    private static function rfc3339(mixed $value): ?string
    {
        if ($value instanceof DateTimeInterface) {
            $date = DateTimeImmutable::createFromInterface($value);
            // RFC 3339 offsets stop at minutes (old local mean times have seconds).
            if ($date->getOffset() % 60 !== 0) {
                $date = $date->setTimezone(new DateTimeZone('UTC'));
            }
            // RFC 3339 years have four digits, and there is no year 0: in its own offset and in the one sent.
            foreach ([$value->format('Y'), $date->format('Y')] as $year) {
                if ((int) $year < 1 || (int) $year > 9999) {
                    return null;
                }
            }
            $fraction = $date->format('u');

            return $date->format('Y-m-d\TH:i:s') . ($fraction === '000000' ? '' : ".$fraction") . $date->format('P');
        }
        if (!is_string($value)) {
            return null;
        }
        $text = strtoupper(Text::trim($value));
        if (preg_match(self::RFC3339, $text, $match) !== 1) {
            return null;
        }

        return checkdate((int) $match[2], (int) $match[3], (int) $match[1]) ? $text : null;
    }
}
