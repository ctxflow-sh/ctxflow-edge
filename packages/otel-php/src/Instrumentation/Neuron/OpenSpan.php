<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Neuron;

use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\Context\ScopeInterface;

/**
 * A started span and, when it is current, the scope that makes it so. A tool span of a parallel batch is
 * not current (null scope) and is ended on its own; `$toolId` and `$toolName` pair it with its `ToolCalled`.
 *
 * @internal
 */
final class OpenSpan
{
    public function __construct(
        public readonly SpanInterface $span,
        public readonly ?ScopeInterface $scope,
        public readonly ?string $toolId = null,
        public readonly ?string $toolName = null,
    ) {}
}
