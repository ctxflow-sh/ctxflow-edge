<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;

/**
 * Run `$block` with the identity in the baggage: every span started inside carries it.
 * Returns what `$block` returns and restores the context on exit.
 *
 * @template T
 * @param callable(): T $block
 * @return T
 */
function conversation(
    callable $block,
    string $conversationId,
    ?string $userId = null,
    ?string $sessionId = null,
    mixed $turn = null,
    ?string $title = null,
): mixed {
    $scope = Conversation::start($conversationId, $userId, $sessionId, $turn, $title);
    try {
        return $block();
    } finally {
        $scope->detach();
    }
}

/**
 * Run `$block` as one agent turn: an `invoke_agent <agent>` span (GenAI semconv) that is current while
 * the block runs, so the LLM calls inside nest under it. The core makes the turn of the conversation
 * from this span. An exception is recorded (ERROR status, `error.type`) and rethrown unchanged.
 *
 * @template T
 * @param callable(): T $block
 * @return T
 */
function agentTurn(callable $block, string $agent): mixed
{
    $span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
        ->spanBuilder("invoke_agent $agent")
        ->setSpanKind(SpanKind::KIND_INTERNAL)
        ->setAttribute(Semconv::GEN_AI_OPERATION, Semconv::OPERATION_INVOKE_AGENT)
        ->setAttribute('gen_ai.agent.name', $agent)
        ->startSpan();
    $scope = $span->activate();
    try {
        return $block();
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

Ctxflow::bootstrap();
