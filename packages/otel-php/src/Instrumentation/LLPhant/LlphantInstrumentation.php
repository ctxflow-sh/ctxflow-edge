<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;
use GuzzleHttp\Client as GuzzleClient;
use GuzzleHttp\HandlerStack;
use GuzzleHttp\Promise\Create;
use GuzzleHttp\Promise\PromiseInterface;
use GuzzleHttp\Utils;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use LLPhant\Chat\OpenAIResponseErrorsProcessor;
use LLPhant\OpenAIConfig;
use OpenAI;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use Psr\Http\Message\RequestInterface;
use Throwable;

/**
 * Instrumentation of LLPhant (`theodo-group/llphant`, an optional package: it is in `suggest`, never in `require`).
 *
 * LLPhant's OpenAI chat sends through an `openai-php/client` client that the app may inject
 * (`OpenAIConfig::$client`), so the LLM calls reuse the openai-php instrumentation: `openAiConfig()` gives
 * a config whose client sends through the traced HTTP client, and the chat completions get their GenAI
 * span (model, tokens, messages, error type) from there. LLPhant has no agent concept: wrap the calls of one
 * turn in `agentTurn()`. What LLPhant adds is the tool calls, which the model drives inside `generateChat()`:
 * `tool()` gives each one an `execute_tool <name>` span.
 *
 * ```php
 * $chat = new OpenAIChat(LlphantInstrumentation::openAiConfig(model: 'gpt-4o-mini'));
 * $chat->addTool(LlphantInstrumentation::tool($functionInfo));
 * ```
 *
 * Only the OpenAI chat is covered (not LLPhant's Anthropic, Mistral, Ollama or Gemini chats, and not its embeddings).
 */
final class LlphantInstrumentation
{
    use LogsMessagesTrait;

    /**
     * An `OpenAIConfig` whose client is an `openai-php/client` client that sends through the traced HTTP client.
     * The arguments are those of `OpenAIConfig` (the API key and the base URL come from `OPENAI_API_KEY` and
     * `OPENAI_BASE_URL` when null), plus `$timeout` in seconds. The HTTP errors of LLPhant (`HttpException` on a
     * non-2xx answer) stay as they are; the span of the call sees the answer before that, so its `error.type`
     * is the error code of the API. Streamed chats (`generateChatStream()`) work as before and are not traced.
     * If the API key or the URL is missing (no warning), or the hook fails (one warning), the
     * config comes back with no client: LLPhant then builds its own client (untraced) and raises its own errors.
     *
     * @param array<string, mixed> $modelOptions
     */
    public static function openAiConfig(
        ?string $apiKey = null,
        ?string $url = null,
        ?string $model = null,
        array $modelOptions = [],
        ?float $timeout = null,
    ): OpenAIConfig {
        $config = new OpenAIConfig($apiKey, $url, $model, null, $modelOptions);
        $config->timeout = $timeout;
        if ($config->apiKey === null || $config->apiKey === '' || $config->url === null || $config->url === '') {
            return $config;
        }
        try {
            $config->client = OpenAI::factory()
                ->withApiKey($config->apiKey)
                ->withBaseUri($config->url)
                ->withHttpClient(self::httpClient($timeout))
                ->make();
        } catch (Throwable $e) {
            self::logWarning('ctxflow llphant instrumentation is off, the chat is not traced: ' . $e->getMessage());
        }

        return $config;
    }

    /**
     * A copy of `$tool` whose calls get an `execute_tool <name>` span (GenAI semconv: tool name, description,
     * arguments as JSON, result as the text or as JSON, `error.type` and the error status when it throws). LLPhant calls
     * `$tool->instance->{$tool->name}(...$arguments)`, so the instance is wrapped: `$tool->instance` of the result is a
     * `TracedTool`, use `instanceOf()` to get the app's object. The call is LLPhant's own `callWithArguments()`,
     * so argument coercion (non-strict types) is unchanged. The exception of a tool is
     * rethrown unchanged. The span has no `gen_ai.tool.call.id`: LLPhant does not give it to the tool.
     */
    public static function tool(FunctionInfo $tool): FunctionInfo
    {
        try {
            $traced = clone $tool;
            $traced->instance = new TracedTool(clone $tool);
        } catch (Throwable $e) {
            self::logWarning('ctxflow llphant instrumentation is off, the tool is not traced: ' . $e->getMessage());

            return $tool;
        }

        return $traced;
    }

    /**
     * The tool instance of the app behind a `FunctionInfo` made by `tool()`. Note that `$tool->instance` (and
     * `$chat->functionsCalled[]->definition->instance`) of a traced tool holds the span wrapper, not the app's object.
     */
    public static function instanceOf(FunctionInfo $tool): mixed
    {
        return $tool->instance instanceof TracedTool ? $tool->instance->ctxflowInstance() : $tool->instance;
    }

    /**
     * The client of the config: the app's Guzzle client with LLPhant's own error middleware, over a terminal
     * handler that sends through the traced client. The trace is under the middleware, so it sees the body of
     * a refused call; a streamed request skips it and goes to the bare Guzzle handler, so it meets the same middleware (redirects, `http_errors`, LLPhant's error check) as with a plain client.
     */
    private static function httpClient(?float $timeout): GuzzleClient
    {
        $options = $timeout === null ? [] : ['timeout' => $timeout, 'connect_timeout' => $timeout, 'read_timeout' => $timeout];
        $plain = new GuzzleClient($options);
        $traced = OpenAiInstrumentation::httpClient($plain);
        $raw = Utils::chooseHandler();
        $stack = HandlerStack::create(
            static function (RequestInterface $request, array $requestOptions) use ($raw, $traced): PromiseInterface {
                if (($requestOptions['stream'] ?? false) === true) {
                    return $raw($request, $requestOptions); // the stack around this handler is the one of a plain client
                }
                try {
                    return Create::promiseFor($traced->sendRequest($request));
                } catch (Throwable $e) {
                    return Create::rejectionFor($e);
                }
            },
        );
        $stack->push(OpenAIResponseErrorsProcessor::createResponseModifier());

        return new GuzzleClient([...$options, 'handler' => $stack]);
    }
}
