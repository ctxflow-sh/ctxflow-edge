<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Neuron;

use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\Context\ScopeInterface;

/**
 * A started span and the scope that makes it current.
 *
 * @internal
 */
final class OpenSpan
{
    public function __construct(
        public readonly SpanInterface $span,
        public readonly ScopeInterface $scope,
    ) {}
}
