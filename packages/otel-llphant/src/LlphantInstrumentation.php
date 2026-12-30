<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use Ctxflow\Otel\GenAi\AnthropicDialect;
use Ctxflow\Otel\GenAi\GenAiDialect;
use Ctxflow\Otel\GenAi\OllamaDialect;
use Ctxflow\Otel\GenAi\OpenAiDialect;
use Ctxflow\Otel\GenAi\TracedHttpClient;
use GuzzleHttp\Client as GuzzleClient;
use GuzzleHttp\HandlerStack;
use GuzzleHttp\Promise\Create;
use GuzzleHttp\Promise\PromiseInterface;
use GuzzleHttp\Utils;
use Http\Discovery\Psr18ClientDiscovery;
use LLPhant\AnthropicConfig;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use LLPhant\Chat\OllamaChat;
use LLPhant\Chat\OpenAIResponseErrorsProcessor;
use LLPhant\Embeddings\EmbeddingGenerator\Ollama\OllamaEmbeddingGenerator;
use LLPhant\GeminiOpenAIConfig;
use LLPhant\MistralAIConfig;
use LLPhant\OllamaConfig;
use LLPhant\OpenAIConfig;
use OpenAI;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use Psr\Http\Client\ClientInterface;
use Psr\Http\Message\RequestInterface;
use Psr\Log\LoggerInterface;
use Psr\Log\NullLogger;
use Throwable;

/**
 * Instrumentation of LLPhant (`theodo-group/llphant`, an optional package: it is in `suggest`, never in `require`).
 *
 * The LLM calls are read from the HTTP layer, with the traced PSR-18 client of the openai-php instrumentation and
 * one `GenAiDialect` per provider API. Each chat class takes its HTTP client from a different place, so each has a
 * builder that makes the config (or the object) with a traced client:
 *
 * | LLPhant class | Builder | Wire format |
 * |---|---|---|
 * | `OpenAIChat`, OpenAI embeddings | `openAiConfig()` | OpenAI chat completions, embeddings |
 * | `MistralAIChat`, `MistralEmbeddingGenerator` | `mistralConfig()` | the same, as `mistral_ai` |
 * | `GeminiAIChat` (OpenAI-compatible endpoint) | `geminiConfig()` | the same, as `gcp.gemini` |
 * | `AnthropicChat` | `anthropicConfig()` | Anthropic Messages |
 * | `OllamaChat` | `ollamaChat()` | Ollama `/api/chat` |
 * | `OllamaEmbeddingGenerator` | `ollamaEmbeddingGenerator()` | Ollama `/api/embed` |
 *
 * LLPhant has no agent concept: wrap the calls of one turn in `agentTurn()`. What LLPhant adds is the tool calls,
 * which the model drives inside `generateChat()`: `tool()` gives each one an `execute_tool <name>` span.
 *
 * ```php
 * $chat = new OpenAIChat(LlphantInstrumentation::openAiConfig(model: 'gpt-4o-mini'));
 * $chat->addTool(LlphantInstrumentation::tool($functionInfo));
 * ```
 *
 * Scope names: the spans of the OpenAI path keep the scope of the openai-php instrumentation
 * (`ctxflow.instrumentation.openai-php`); those of the other providers, and the tool spans, have
 * `ctxflow.instrumentation.llphant`.
 *
 * Not covered: streamed chats, `embedDocuments()` of the OpenAI and Mistral generators (LLPhant sends it through a
 * client it discovers, not through the config), and the other chat and embedding classes (LM Studio, Voyage AI).
 */
final class LlphantInstrumentation
{
    use LogsMessagesTrait;

    private const SCOPE_NAME = 'ctxflow.instrumentation.llphant';

    /**
     * An `OpenAIConfig` whose client is an `openai-php/client` client that sends through the traced HTTP client.
     * The arguments are those of `OpenAIConfig` (the API key and the base URL come from `OPENAI_API_KEY` and
     * `OPENAI_BASE_URL` when null), plus `$timeout` in seconds. Use it for `OpenAIChat` and the OpenAI embedding
     * generators. An answer that is not 2xx is a failure of the span, as it is for LLPhant, which throws
     * `HttpException`: the exception stays as it is, and the `error.type` of the span is the error code of the API
     * (else the HTTP status). Streamed chats (`generateChatStream()`) work as before and are not traced.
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
        return self::withClient(new OpenAIConfig($apiKey, $url, $model, null, $modelOptions), 'openai', $timeout);
    }

    /**
     * A `MistralAIConfig` whose client sends through the traced HTTP client (`gen_ai.provider.name` = `mistral_ai`).
     * Use it for `MistralAIChat` and `MistralEmbeddingGenerator`. The key comes from `MISTRAL_API_KEY` when null.
     * The rest is as for `openAiConfig()`.
     *
     * @param array<string, mixed> $modelOptions
     */
    public static function mistralConfig(
        ?string $apiKey = null,
        ?string $url = null,
        ?string $model = null,
        array $modelOptions = [],
        ?float $timeout = null,
    ): MistralAIConfig {
        $config = $url === null ? new MistralAIConfig($apiKey, model: $model, modelOptions: $modelOptions) : new MistralAIConfig($apiKey, $url, $model, null, $modelOptions);

        return self::withClient($config, 'mistral_ai', $timeout);
    }

    /**
     * A `GeminiOpenAIConfig` whose client sends through the traced HTTP client (`gen_ai.provider.name` =
     * `gcp.gemini`). Use it for `GeminiAIChat`, which talks to the OpenAI-compatible endpoint of Gemini. The key
     * comes from `GEMINI_API_KEY` when null. The rest is as for `openAiConfig()`.
     */
    public static function geminiConfig(?string $apiKey = null, ?string $url = null, ?string $model = null, ?float $timeout = null): GeminiOpenAIConfig
    {
        $config = $url === null ? new GeminiOpenAIConfig($apiKey) : new GeminiOpenAIConfig($apiKey, $url);
        $config->model = $model ?? $config->model;

        return self::withClient($config, 'gcp.gemini', $timeout);
    }

    /**
     * An `AnthropicConfig` whose client sends through the traced HTTP client (one `chat` span per `/v1/messages`
     * request). The arguments are those of `AnthropicConfig`; `$client` is the PSR-18 client to trace (discovered
     * when null). Streamed chats are not traced.
     *
     * @param array<string, mixed> $modelOptions
     */
    public static function anthropicConfig(
        ?string $apiKey = null,
        ?string $model = null,
        int $maxTokens = 1024,
        array $modelOptions = [],
        ?string $url = null,
        ?string $apiVersion = null,
        bool $promptCaching = false,
        ?ClientInterface $client = null,
    ): AnthropicConfig {
        try {
            $traced = self::tracedClient(new AnthropicDialect(), $client ?? Psr18ClientDiscovery::find());
        } catch (Throwable $e) {
            self::logWarning('ctxflow llphant instrumentation is off, the chat is not traced: ' . $e->getMessage());
            $traced = $client;
        }

        return new AnthropicConfig(
            model: $model ?? AnthropicConfig::CLAUDE_4_5_HAIKU,
            maxTokens: $maxTokens,
            modelOptions: $modelOptions,
            apiKey: $apiKey,
            client: $traced,
            url: $url,
            apiVersion: $apiVersion,
            promptCaching: $promptCaching,
        );
    }

    /**
     * An `OllamaChat` whose Guzzle client (its public `$client`, which LLPhant builds in the constructor and which
     * has no other injection point) is replaced by one with the same options that sends through the traced HTTP
     * client. Errors are those of a plain Guzzle client. Streamed chats are not traced.
     */
    public static function ollamaChat(OllamaConfig $config, ?LoggerInterface $logger = null): OllamaChat
    {
        $chat = new OllamaChat($config, $logger ?? new NullLogger());
        try {
            // The options that the constructor of `OllamaChat` of LLPhant 1.10 gives its client.
            $options = ['base_uri' => $config->url, 'timeout' => $config->timeout, 'connect_timeout' => $config->timeout, 'read_timeout' => $config->timeout];
            if ($config->apiKey !== null && $config->apiKey !== '') {
                $options['headers'] = ['Authorization' => 'Bearer ' . $config->apiKey];
            }
            // The inner client has the same options (timeouts, headers) and follows redirects itself, under the trace:
            // a followed redirect is one `chat` span that ends with the final answer.
            $chat->client = self::guzzleOver(self::tracedClient(new OllamaDialect(), new FollowingClient(new GuzzleClient($options))), $options, llphantErrors: false);
        } catch (Throwable $e) {
            self::logWarning('ctxflow llphant instrumentation is off, the chat is not traced: ' . $e->getMessage());
        }

        return $chat;
    }

    /** An `OllamaEmbeddingGenerator` that sends through the traced HTTP client (one `embeddings` span per `embedText()`). */
    public static function ollamaEmbeddingGenerator(OllamaConfig $config): OllamaEmbeddingGenerator
    {
        try {
            // The client that LLPhant 1.10 uses when it is given none: Guzzle with the timeout, else the discovered one.
            $http = self::tracedClient(new OllamaDialect(), $config->timeout === null ? Psr18ClientDiscovery::find() : new GuzzleClient(['timeout' => $config->timeout, 'connect_timeout' => $config->timeout, 'read_timeout' => $config->timeout]));
        } catch (Throwable $e) {
            self::logWarning('ctxflow llphant instrumentation is off, the embeddings are not traced: ' . $e->getMessage());
            $http = null;
        }

        return new OllamaEmbeddingGenerator($config, $http);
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
     * Give an OpenAI-compatible config a client that sends through the traced client of `$provider`.
     *
     * @template T of OpenAIConfig
     * @param T $config
     * @return T
     */
    private static function withClient(OpenAIConfig $config, string $provider, ?float $timeout): OpenAIConfig
    {
        $config->timeout = $timeout;
        if ($config->apiKey === null || $config->apiKey === '' || $config->url === null || $config->url === '') {
            return $config;
        }
        try {
            $options = $timeout === null ? [] : ['timeout' => $timeout, 'connect_timeout' => $timeout, 'read_timeout' => $timeout];
            $traced = self::tracedClient(new OpenAiDialect($provider === 'openai' ? null : $provider), new GuzzleClient($options), $provider === 'openai' ? TracedHttpClient::SCOPE_NAME : self::SCOPE_NAME);
            $http = self::guzzleOver($traced, $options, llphantErrors: true);
            $config->client = OpenAI::factory()->withApiKey($config->apiKey)->withBaseUri($config->url)->withHttpClient($http)->make();
        } catch (Throwable $e) {
            self::logWarning('ctxflow llphant instrumentation is off, the chat is not traced: ' . $e->getMessage());
        }

        return $config;
    }

    private static function tracedClient(GenAiDialect $dialect, ClientInterface $http, string $scope = self::SCOPE_NAME): ClientInterface
    {
        return new TracedHttpClient($http, $dialect, $scope);
    }

    /**
     * A Guzzle client over a terminal handler that sends through `$traced`. The trace is under the middleware of
     * `$stack`, so it sees the body of a refused call; a streamed request skips it and goes to the bare Guzzle handler,
     * so it meets the same middleware (redirects, `http_errors`, LLPhant's error check) as with a plain client.
     *
     * @param array<string, mixed> $options Guzzle options
     * @param bool $llphantErrors add the check of LLPhant's OpenAI chats (`HttpException` on a non-2xx answer)
     */
    private static function guzzleOver(ClientInterface $traced, array $options, bool $llphantErrors): GuzzleClient
    {
        $raw = Utils::chooseHandler();
        $handler = static function (RequestInterface $request, array $requestOptions) use ($raw, $traced): PromiseInterface {
            if (($requestOptions['stream'] ?? false) === true) {
                return $raw($request, $requestOptions); // the stack around this handler is the one of a plain client
            }
            try {
                return Create::promiseFor($traced->sendRequest($request));
            } catch (Throwable $e) {
                return Create::rejectionFor($e);
            }
        };

        $stack = HandlerStack::create($handler);
        if ($llphantErrors) {
            $stack->push(OpenAIResponseErrorsProcessor::createResponseModifier());
        }

        return new GuzzleClient([...$options, 'handler' => $stack]);
    }
}
