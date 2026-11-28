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
 * A scenario is data: narrow a decoded JSON value, and fail loudly on a wrong shape.
 *
 * @return array<mixed>
 */
function arr(mixed $value): array
{
    return is_array($value) ? $value : throw new InvalidArgumentException('scenario: expected an object or list');
}

function text(mixed $value): string
{
    return is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
}

/** @param array<mixed> $step */
function optionalText(array $step, string $key): ?string
{
    return isset($step[$key]) ? text($step[$key]) : null;
}

/**
 * @param array<mixed> $step
 * @return array<non-empty-string, mixed>
 */
function retrievalAttributes(array $step): array
{
    $attributes = [OI_KIND => 'RETRIEVER'];
    if (isset($step['query'])) {
        $attributes['input.value'] = text($step['query']);
    }
    foreach (arr($step['documents']) as $i => $doc) {
        $doc = arr($doc);
        $prefix = "retrieval.documents.$i.document";
        $attributes["$prefix.id"] = text($doc['id']);
        $attributes["$prefix.content"] = text($doc['text']);
        if (isset($doc['score'])) {
            $attributes["$prefix.score"] = $doc['score'];
        }
    }

    return $attributes;
}

/**
 * @param array<mixed> $step
 * @return array<non-empty-string, mixed>
 */
function llmAttributes(array $step): array
{
    $attributes = [
        OI_KIND => 'LLM',
        'llm.output_messages.0.message.role' => 'assistant',
        'llm.output_messages.0.message.content' => text($step['output']),
    ];
    if (isset($step['model'])) {
        $attributes['llm.model_name'] = text($step['model']);
    }
    if (isset($step['prompt'])) {
        $attributes['input.value'] = text($step['prompt']);
    }

    return $attributes;
}

/** @param array<mixed> $steps */
function runSteps(TracerInterface $tracer, array $steps): void
{
    foreach ($steps as $step) {
        runStep($tracer, arr($step));
    }
}

/** @param array<mixed> $step */
function runStep(TracerInterface $tracer, array $step): void
{
    $op = text($step['op']);
    if ($op === 'conversation') {
        conversation(
            static fn() => runSteps($tracer, arr($step['steps'])),
            text($step['id']),
            optionalText($step, 'user_id'),
            optionalText($step, 'session_id'),
            $step['turn'] ?? null,
        );

        return;
    }
    $attributes = match ($op) {
        'span' => arr($step['attributes'] ?? []),
        'retrieval' => retrievalAttributes($step),
        'llm' => llmAttributes($step),
        default => throw new InvalidArgumentException("unknown step '$op'"),
    };
    $name = optionalText($step, 'name') ?? ['retrieval' => 'retrieve', 'llm' => 'generate'][$op] ?? '';
    if ($name === '') {
        throw new InvalidArgumentException('scenario: a span needs a name');
    }
    usleep(CLOCK_STEP_US);
    $span = $tracer->spanBuilder($name)->startSpan();
    foreach ($attributes as $key => $value) {
        if ($key === '' || !(is_scalar($value) || is_array($value))) {
            throw new InvalidArgumentException('scenario: bad attribute');
        }
        $span->setAttribute((string) $key, $value);
    }
    $scope = $span->activate();
    try {
        runSteps($tracer, arr($step['steps'] ?? []));
    } finally {
        $scope->detach();
        $span->end();
    }
}

$scenario = arr(json_decode((string) file_get_contents($argv[1] ?? ''), true, 512, JSON_THROW_ON_ERROR));
$provider = Ctxflow::init();
runSteps(Globals::tracerProvider()->getTracer('ctxflow-conformance'), arr($scenario['steps']));
$provider->shutdown();
