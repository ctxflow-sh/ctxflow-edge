<?php

declare(strict_types=1);

/**
 * PHP conformance driver: plays one scenario with `Ctxflow::init()` and the OTel API.
 *
 * Usage: `php run.php <scenario.json>`. The harness sets the environment (the scenario `env` and
 * `OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
 * section 7. Needs `composer install` in `packages/otel-php`.
 */

use Ctxflow\Otel\Ctxflow;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\TracerInterface;

use function Ctxflow\Otel\conversation;

require __DIR__ . '/../../../packages/otel-php/vendor/autoload.php';

const OI_KIND = 'openinference.span.kind';
// Spans start at least 2 ms apart, so the order of their start times survives a 1 ms clock.
const CLOCK_STEP_US = 2000;

/**
 * @param array<string, mixed> $step
 * @return array<string, mixed>
 */
function retrievalAttributes(array $step): array
{
    $attributes = [OI_KIND => 'RETRIEVER'];
    if (isset($step['query'])) {
        $attributes['input.value'] = $step['query'];
    }
    foreach ($step['documents'] as $i => $doc) {
        $prefix = "retrieval.documents.$i.document";
        $attributes["$prefix.id"] = $doc['id'];
        $attributes["$prefix.content"] = $doc['text'];
        if (isset($doc['score'])) {
            $attributes["$prefix.score"] = $doc['score'];
        }
    }

    return $attributes;
}

/**
 * @param array<string, mixed> $step
 * @return array<string, mixed>
 */
function llmAttributes(array $step): array
{
    $attributes = [
        OI_KIND => 'LLM',
        'llm.output_messages.0.message.role' => 'assistant',
        'llm.output_messages.0.message.content' => $step['output'],
    ];
    if (isset($step['model'])) {
        $attributes['llm.model_name'] = $step['model'];
    }
    if (isset($step['prompt'])) {
        $attributes['input.value'] = $step['prompt'];
    }

    return $attributes;
}

/** @param list<array<string, mixed>> $steps */
function runSteps(TracerInterface $tracer, array $steps): void
{
    foreach ($steps as $step) {
        runStep($tracer, $step);
    }
}

/** @param array<string, mixed> $step */
function runStep(TracerInterface $tracer, array $step): void
{
    $op = $step['op'];
    if ($op === 'conversation') {
        conversation(
            static fn() => runSteps($tracer, $step['steps']),
            $step['id'],
            $step['user_id'] ?? null,
            $step['session_id'] ?? null,
            $step['turn'] ?? null,
        );

        return;
    }
    $attributes = match ($op) {
        'span' => $step['attributes'] ?? [],
        'retrieval' => retrievalAttributes($step),
        'llm' => llmAttributes($step),
        default => throw new InvalidArgumentException("unknown step '$op'"),
    };
    $defaultName = ['retrieval' => 'retrieve', 'llm' => 'generate'][$op] ?? '';
    usleep(CLOCK_STEP_US);
    $span = $tracer->spanBuilder($step['name'] ?? $defaultName)->startSpan();
    $span->setAttributes($attributes);
    $scope = $span->activate();
    try {
        runSteps($tracer, $step['steps'] ?? []);
    } finally {
        $scope->detach();
        $span->end();
    }
}

$scenario = json_decode((string) file_get_contents($argv[1]), true, 512, JSON_THROW_ON_ERROR);
$provider = Ctxflow::init();
runSteps(Globals::tracerProvider()->getTracer('ctxflow-conformance'), $scenario['steps']);
$provider->shutdown();
