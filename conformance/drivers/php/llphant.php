<?php

declare(strict_types=1);

/**
 * The `llphant_chat` and `llphant_embed` steps of the PHP driver: one chat of a real LLPhant chat class (OpenAI,
 * Mistral, Gemini, Anthropic or Ollama), or one `embedText()` of a real embedding generator (OpenAI, Mistral or
 * Ollama), pointed at the stub and instrumented by the SDK. Kept apart from run.php so that the driver runs
 * without LLPhant and its class names (`HttpException`) do not meet those of the other libraries. Returns the
 * function that plays a step.
 */

use Ctxflow\Otel\Instrumentation\LLPhant\LlphantInstrumentation;
use GuzzleHttp\Exception\BadResponseException;
use LLPhant\Chat\AnthropicChat;
use LLPhant\Chat\ChatInterface;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use LLPhant\Chat\FunctionInfo\Parameter;
use LLPhant\Chat\GeminiAIChat;
use LLPhant\Chat\MistralAIChat;
use LLPhant\Chat\OpenAIChat;
use LLPhant\Embeddings\EmbeddingGenerator\EmbeddingGeneratorInterface;
use LLPhant\Embeddings\EmbeddingGenerator\Mistral\MistralEmbeddingGenerator;
use LLPhant\Embeddings\EmbeddingGenerator\OpenAI\OpenAI3SmallEmbeddingGenerator;
use LLPhant\Exception\HttpException;
use LLPhant\OllamaConfig;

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

/** The stub is at `$root` (the base URI of the OpenAI API without its `/v1`); each other provider has a path prefix. */
function llphantOllamaConfig(string $root, string $model): OllamaConfig
{
    $config = new OllamaConfig();
    $config->model = $model;
    $config->url = "$root/ollama/api/";

    return $config;
}

/** The real LLPhant chat of the `provider` of the step (default `openai`), built by the instrumentation. */
function llphantChat(string $provider, string $model, string $baseUri): ChatInterface
{
    $root = preg_replace('#/v1$#', '', $baseUri) ?? $baseUri;

    return match ($provider) {
        'openai' => new OpenAIChat(LlphantInstrumentation::openAiConfig('sk-conformance', $baseUri, $model)),
        'mistral' => new MistralAIChat(LlphantInstrumentation::mistralConfig('sk-conformance', "$root/mistral/v1", $model)),
        'gemini' => new GeminiAIChat(LlphantInstrumentation::geminiConfig('sk-conformance', "$root/gemini/v1beta/openai", $model)),
        'anthropic' => new AnthropicChat(LlphantInstrumentation::anthropicConfig('sk-conformance', $model, url: "$root/anthropic")),
        'ollama' => LlphantInstrumentation::ollamaChat(llphantOllamaConfig($root, $model)),
        default => throw new InvalidArgumentException('scenario: unknown llphant provider'),
    };
}

/** The real LLPhant embedding generator of the `provider` of the step, built by the instrumentation. */
function llphantEmbedder(string $provider, string $model, string $baseUri): EmbeddingGeneratorInterface
{
    $root = preg_replace('#/v1$#', '', $baseUri) ?? $baseUri;

    return match ($provider) {
        'openai' => new OpenAI3SmallEmbeddingGenerator(LlphantInstrumentation::openAiConfig('sk-conformance', $baseUri, $model)),
        'mistral' => new MistralEmbeddingGenerator(LlphantInstrumentation::mistralConfig('sk-conformance', "$root/mistral/v1", $model)),
        'ollama' => LlphantInstrumentation::ollamaEmbeddingGenerator(llphantOllamaConfig($root, $model)),
        default => throw new InvalidArgumentException('scenario: unknown llphant embeddings provider'),
    };
}

/**
 * A chat: LLPhant runs the tool calls of the model itself, the driver gives it the tools of the step. An embedding:
 * `embedText()`, and a check that it got a vector.
 *
 * @param array<mixed> $step
 */
return static function (array $step, string $baseUri): void {
    // A scenario is data: a wrong shape fails loudly. (Self-contained: run.php is not part of every analysis.)
    $text = static fn(mixed $value): string => is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
    $arr = static fn(mixed $value): array => is_array($value) ? $value : throw new InvalidArgumentException('scenario: expected an object or list');
    if (($step['op'] ?? null) === 'llphant_embed') {
        if (llphantEmbedder($text($step['provider'] ?? null), $text($step['model'] ?? null), $baseUri)->embedText($text($step['input'] ?? null)) === []) {
            throw new RuntimeException('scenario: no vector');
        }

        return;
    }
    $chat = llphantChat(isset($step['provider']) ? $text($step['provider']) : 'openai', $text($step['model'] ?? null), $baseUri);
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
        if (($step['expect_error'] ?? false) !== true || !($e instanceof HttpException || $e instanceof BadResponseException)) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the call had to fail');
    }
};
