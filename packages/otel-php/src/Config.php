<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use InvalidArgumentException;

/** Settings read from `CTXFLOW_*` (sdk-spec 2.1). `OTEL_*` is read by the OpenTelemetry SDK. */
final readonly class Config
{
    /** `OTEL_*` exporter defaults, set when the user has not set the variable (sdk-spec 2.2). */
    public const OTEL_ENV_DEFAULTS = [
        'OTEL_TRACES_EXPORTER' => 'otlp_proto_http',
        'OTEL_EXPORTER_OTLP_PROTOCOL' => 'http/protobuf',
        'OTEL_METRICS_EXPORTER' => 'none',
        'OTEL_LOGS_EXPORTER' => 'none',
    ];

    private const TRUE = ['1', 'true', 'on', 'yes'];
    private const FALSE = ['0', 'false', 'off', 'no'];
    private const DIGITS = '\p{Nd}(?:_?\p{Nd})*';

    /** @param list<string> $usageRetrievalTools sorted, unique */
    public function __construct(
        public bool $deterministicIds = false,
        public bool $usage = true,
        public float $usageThreshold = 0.2,
        public array $usageRetrievalTools = [],
    ) {}

    /**
     * @param array<string, string>|null $env default: the process environment
     * @throws InvalidArgumentException on a bad value; the message starts with `NAME=`
     */
    public static function fromEnv(?array $env = null): self
    {
        $env ??= getenv();
        $read = static fn(string $name): string => Text::trim($env[$name] ?? '');
        $tools = array_unique(array_filter(array_map(Text::trim(...), explode(',', $read('CTXFLOW_USAGE_RETRIEVAL_TOOLS'))), static fn(string $n): bool => $n !== ''));
        sort($tools, SORT_STRING);

        return new self(
            in_array(strtolower($read('CTXFLOW_DETERMINISTIC_IDS')), self::TRUE, true),
            self::flag('CTXFLOW_USAGE', $read('CTXFLOW_USAGE')),
            self::threshold($read('CTXFLOW_USAGE_THRESHOLD')),
            $tools,
        );
    }

    private static function flag(string $name, string $value): bool
    {
        $value = strtolower($value);
        if ($value !== '' && !in_array($value, self::TRUE, true) && !in_array($value, self::FALSE, true)) {
            throw new InvalidArgumentException("$name=$value is not valid: use `on` or `off`");
        }

        return !in_array($value, self::FALSE, true);
    }

    /** A number in (0, 1], read with the grammar of sdk-spec 2.1 (Unicode digits, no hex, no `inf`). */
    private static function threshold(string $value): float
    {
        $name = 'CTXFLOW_USAGE_THRESHOLD';
        if ($value === '') {
            return 0.2;
        }
        $d = self::DIGITS;
        if (preg_match("/^[+-]?(?:$d(?:\\.(?:$d)?)?|\\.$d)(?:[eE][+-]?$d)?$/uD", $value) !== 1) {
            throw new InvalidArgumentException("$name=$value is not valid: use a number in (0, 1]");
        }
        $ascii = preg_replace_callback('/\p{Nd}/u', static fn(array $m): string => (string) self::digitValue($m[0]), $value);
        $number = (float) str_replace('_', '', (string) $ascii);
        if (!is_finite($number) || $number <= 0.0 || $number > 1.0) {
            throw new InvalidArgumentException("$name=$value is not valid: use a number in (0, 1]");
        }

        return $number;
    }

    /** Value of an Nd digit: Nd digits come in contiguous runs of ten from zero, so it is the distance to the run start, modulo ten. */
    private static function digitValue(string $digit): int
    {
        $code = mb_ord($digit, 'UTF-8');
        $before = 0;
        while ($code - $before - 1 >= 0 && preg_match('/^\p{Nd}$/u', (string) mb_chr($code - $before - 1, 'UTF-8')) === 1) {
            ++$before;
        }

        return $before % 10;
    }
}
