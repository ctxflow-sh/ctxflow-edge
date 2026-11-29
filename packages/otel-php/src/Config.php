<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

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

    public function __construct(
        public bool $deterministicIds = false,
    ) {}

    /** @param array<string, string>|null $env default: the process environment */
    public static function fromEnv(?array $env = null): self
    {
        $env ??= getenv();
        $read = static fn(string $name): string => Text::trim($env[$name] ?? '');

        return new self(in_array(strtolower($read('CTXFLOW_DETERMINISTIC_IDS')), self::TRUE, true));
    }
}
