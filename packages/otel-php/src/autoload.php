<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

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
): mixed {
    $scope = Conversation::start($conversationId, $userId, $sessionId, $turn);
    try {
        return $block();
    } finally {
        $scope->detach();
    }
}

Ctxflow::bootstrap();
