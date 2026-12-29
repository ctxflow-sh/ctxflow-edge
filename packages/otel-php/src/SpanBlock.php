<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\StatusCode;

/**
 * Run a block inside a span that ends when the block is done.
 *
 * @internal Used by `agentTurn()`, `tool()` and `Selection`; not part of the public API.
 */
final class SpanBlock
{
    private function __construct() {}

    /**
     * Make `$span` current, run `$run`, and end the span. An exception is recorded on it (`error.type`, ERROR status)
     * and rethrown unchanged.
     *
     * @template T
     * @param callable(): T $run
     * @return T
     */
    public static function run(SpanInterface $span, callable $run): mixed
    {
        $scope = $span->activate();
        try {
            return $run();
        } catch (\Throwable $e) {
            $span->setAttribute('error.type', $e::class);
            $span->recordException($e);
            $span->setStatus(StatusCode::STATUS_ERROR, $e->getMessage());
            throw $e;
        } finally {
            $scope->detach();
            $span->end();
        }
    }
}
