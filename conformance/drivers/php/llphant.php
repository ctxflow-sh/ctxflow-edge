<?php

declare(strict_types=1);

/**
 * The `llphant_chat` step of the PHP driver: one chat of the real LLPhant OpenAI client (pointed at the
 * stub), instrumented by the SDK. Kept apart from run.php so that the driver runs without LLPhant and its
 * class names (`HttpException`) do not meet those of the other libraries. Returns the function that plays a step.
 */

use Ctxflow\Otel\Instrumentation\LLPhant\LlphantInstrumentation;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use LLPhant\Chat\FunctionInfo\Parameter;
use LLPhant\Chat\OpenAIChat;
use LLPhant\Exception\HttpException;

/** The tools of a `llphant_chat` step: any method name answers with the canned result of that tool. */
final class ScenarioTools
{
    /** @param array<string, string> $results */
    public function __construct(private readonly array $results) {}

    /** @param array<mixed> $arguments */
    public function __call(string $name, array $arguments): string
    {
        return $this->results[$name] ?? throw new BadMethodCallException("scenario: no tool $name");
    }
}

/**
 * LLPhant runs the tool calls of the model itself; the driver gives it the tools of the step.
 *
 * @param array<mixed> $step
 */
return static function (array $step, string $baseUri): void {
    // A scenario is data: a wrong shape fails loudly. (Self-contained: run.php is not part of every analysis.)
    $text = static fn(mixed $value): string => is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
    $arr = static fn(mixed $value): array => is_array($value) ? $value : throw new InvalidArgumentException('scenario: expected an object or list');
    $chat = new OpenAIChat(LlphantInstrumentation::openAiConfig('sk-conformance', $baseUri, $text($step['model'] ?? null)));
    if (isset($step['system'])) {
        $chat->setSystemMessage($text($step['system']));
    }
    $tools = array_map($arr, $arr($step['tools'] ?? []));
    $instance = new ScenarioTools(array_combine(array_map(static fn(array $t): string => $text($t['name'] ?? null), $tools), array_map(static fn(array $t): string => $text($t['result'] ?? null), $tools)));
    foreach ($tools as $tool) {
        $parameters = array_map(static fn(mixed $p): Parameter => new Parameter($text($arr($p)['name'] ?? null), $text($arr($p)['type'] ?? null), $text($arr($p)['description'] ?? null)), $arr($tool['parameters'] ?? []));
        $chat->addTool(LlphantInstrumentation::tool(new FunctionInfo($text($tool['name'] ?? null), $instance, $text($tool['description'] ?? null), $parameters, $parameters)));
    }
    try {
        $chat->generateText($text($step['prompt'] ?? null));
    } catch (Throwable $e) {
        // The exception the app sees is LLPhant's own, untouched by the instrumentation.
        if (($step['expect_error'] ?? false) !== true || !$e instanceof HttpException) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the call had to fail');
    }
};
