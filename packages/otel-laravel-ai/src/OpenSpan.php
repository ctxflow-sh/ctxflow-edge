<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LaravelAi;

use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\Context\ScopeInterface;

/**
 * A started span that waits for its end event and, when it is current, the scope that makes it so. A borrowed
 * one belongs to another owner, who ends it.
 *
 * @internal
 */
final class OpenSpan
{
    public function __construct(
        public readonly SpanInterface $span,
        public readonly string $invocationId,
        public ?ScopeInterface $scope = null,
        public readonly bool $borrowed = false,
    ) {}
}
