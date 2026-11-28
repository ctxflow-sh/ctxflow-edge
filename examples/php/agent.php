<?php

declare(strict_types=1);

/**
 * Minimal agent with a fake LLM. From the repository root:
 *   composer install --working-dir=examples/php
 *   OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 OTEL_SERVICE_NAME=php-agent php examples/php/agent.php
 */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use OpenTelemetry\API\Globals;

use function Ctxflow\Otel\conversation;

Ctxflow::init();
$tracer = Globals::tracerProvider()->getTracer('my-agent');

conversation(function () use ($tracer): void {
    $span = $tracer->spanBuilder('chat fake-model')->startSpan();
    $span->setAttribute('gen_ai.operation.name', 'chat');
    $span->setAttribute('gen_ai.prompt', 'Hi, who are you?');
    $span->end();
}, 'conv-1', userId: 'u1', turn: 0);
// No shutdown call: the spans are flushed when the script ends.
