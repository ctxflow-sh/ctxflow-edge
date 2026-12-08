<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\ScopeInterface;
use Throwable;

/**
 * The scope of a span that a wrapper opened (`Conversation::start()`): the span is current until `end()`. `detach()`
 * is `end()` without an error, so the scope also works where a plain `ScopeInterface` is expected.
 */
final class SpanScope implements ScopeInterface
{
    private bool $ended = false;

    /** @internal Made by `Conversation::start()`. */
    public function __construct(
        private readonly SpanInterface $span,
        private readonly ScopeInterface $scope,
    ) {}

    public function span(): SpanInterface
    {
        return $this->span;
    }

    /** Mark an error if `$error` is given, close the span and restore the context. The second call does nothing. */
    public function end(?Throwable $error = null): void
    {
        if ($this->ended) {
            return;
        }
        $this->ended = true;
        if ($error !== null) {
            $this->span->recordException($error);
            $this->span->setStatus(StatusCode::STATUS_ERROR, $error->getMessage());
        }
        $this->scope->detach();
        $this->span->end();
    }

    public function detach(): int
    {
        $this->end();

        return 0;
    }
}
