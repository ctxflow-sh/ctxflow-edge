<?php

declare(strict_types=1);

/**
 * The `neuron_agent` step of the PHP driver: one run of a real Neuron AI agent (an OpenAI-compatible
 * provider pointed at the stub), instrumented by the SDK, with the tool of the step when it has one.
 * Kept apart from run.php so that the driver runs without Neuron and its class names (`HttpException`)
 * do not meet those of the other libraries. Returns the function that plays a step.
 */

use Ctxflow\Otel\Instrumentation\Neuron\NeuronInstrumentation;
use NeuronAI\Agent\Agent;
use NeuronAI\Chat\Messages\UserMessage;
use NeuronAI\Exceptions\HttpException;
use NeuronAI\Exceptions\ToolException;
use NeuronAI\Providers\OpenAILike;

require_once __DIR__ . '/neuron-tool.php';

/**
 * @param array<mixed> $step
 */
return static function (array $step, string $baseUri): void {
    // A scenario is data: a wrong shape fails loudly. (Self-contained: run.php is not part of every analysis.)
    $text = static fn(mixed $value): string => is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
    $model = $text($step['model'] ?? null);
    $agent = Agent::make()
        ->setAiProvider(new OpenAILike(baseUri: $baseUri, key: 'sk-conformance', model: $model))
        ->setThreadId('conformance-' . $model);
    if (isset($step['system'])) {
        $agent->setInstructions($text($step['system']));
    }
    if (isset($step['tool'])) {
        $tool = is_array($step['tool']) ? $step['tool'] : throw new InvalidArgumentException('scenario: expected an object');
        $agent->setTools([new ConformanceNeuronTool($text($tool['name'] ?? null), $text($tool['description'] ?? null), $text($tool['result'] ?? null))]);
    }
    if (isset($step['tools'])) {
        foreach (is_array($step['tools']) ? $step['tools'] : throw new InvalidArgumentException('scenario: expected an array') as $extra) {
            $extra = is_array($extra) ? $extra : throw new InvalidArgumentException('scenario: expected an object');
            $agent->addTool(new ConformanceNeuronTool($text($extra['name'] ?? null), $text($extra['description'] ?? null), $text($extra['result'] ?? null), ($extra['fail'] ?? false) === true));
        }
    }
    if (($step['parallel'] ?? false) === true) {
        $agent->parallelToolCalls();
    }
    NeuronInstrumentation::instrument($agent, isset($step['agent']) ? $text($step['agent']) : null);
    try {
        $agent->chat(new UserMessage($text($step['prompt'] ?? null)));
    } catch (Throwable $e) {
        // The exception the app sees is the library's own, untouched by the instrumentation.
        if (($step['expect_error'] ?? false) !== true || !($e instanceof HttpException || $e instanceof ToolException)) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the run had to fail');
    }
};
