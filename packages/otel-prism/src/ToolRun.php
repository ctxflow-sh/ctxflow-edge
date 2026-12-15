<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\Context\ScopeInterface;

/**
 * One execution of a Prism tool: its `execute_tool` span, started when the tool began and ended (with the
 * real end time) once the Prism call is over and the id of the model's tool call is known.
 *
 * @internal
 */
final class ToolRun
{
    public ?int $end = null;

    public ?string $callId = null;

    public function __construct(
        public readonly string $name,
        public readonly string $argumentsKey,
        public readonly int $start,
        public readonly SpanInterface $span,
        public readonly ScopeInterface $scope,
    ) {}
}
