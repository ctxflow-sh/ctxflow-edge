<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

use Closure;
use Ctxflow\Otel\GenAi\TracedHttpClient;
use GuzzleHttp\Client as GuzzleClient;
use Http\Discovery\Psr18ClientDiscovery;
use OpenAI;
use OpenAI\Factory;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use Psr\Http\Client\ClientInterface;
use Psr\Http\Message\RequestInterface;
use Psr\Http\Message\ResponseInterface;
use Throwable;

/**
 * Instrumentation of `openai-php/client` (an optional package: it is in `suggest`, never in `require`).
 *
 * Hook mechanism: the library takes any PSR-18 client in `Factory::withHttpClient()`, so ctxflow
 * decorates that client (`TracedHttpClient`) and reads the chat completion, Responses API and embeddings
 * calls from the HTTP layer. It is plain PHP: no `ext-opentelemetry`, no patching, and it works with every
 * version of the library that has `withHttpClient()` (the HTTP bodies are the contract, not the
 * library classes). The cost is that the app builds its client through this class.
 *
 * ```php
 * $client = OpenAiInstrumentation::factory()->withApiKey($key)->make();
 * ```
 */
final class OpenAiInstrumentation
{
    use LogsMessagesTrait;

    private const SYMFONY_PSR18 = 'Symfony\\Component\\HttpClient\\Psr18Client';

    /**
     * An `OpenAI\Factory` that sends through the traced client. Chain the usual `with*()` calls and `make()`.
     * Streamed calls (`createStreamed()`) are traced too (see `TracedHttpClient`). If the hook cannot be set
     * (an unsupported version of the library) a warning is logged and the plain factory comes back.
     */
    public static function factory(?ClientInterface $http = null): Factory
    {
        return self::instrument(OpenAI::factory(), $http);
    }

    /**
     * Make `$factory` send through the traced client, and keep streaming working: the library builds its
     * stream handler by looking at the class of the client, which it cannot do through the decorator, so
     * this sets the handler the library would have chosen for the inner client (Guzzle, Symfony `Psr18Client`),
     * and sends it through the traced client so that a streamed call has its span.
     * Use it on a factory you build yourself. With another client, set your own `withStreamHandler()`.
     * On any failure it logs a warning and returns `$factory` as it was (no span, the app goes on).
     */
    public static function instrument(Factory $factory, ?ClientInterface $http = null): Factory
    {
        try {
            $http ??= Psr18ClientDiscovery::find();
            $traced = new TracedHttpClient($http);
            $handler = self::streamHandler($http, $traced);
            $factory->withHttpClient($traced);
            if ($handler !== null) {
                $factory->withStreamHandler($handler);
            }
        } catch (Throwable $e) {
            self::logWarning('ctxflow openai-php instrumentation is off, the client is not traced: ' . $e->getMessage());
        }

        return $factory;
    }

    /** Only the client, for libraries that build their own factory: also set a stream handler, or use `instrument()`. */
    public static function httpClient(?ClientInterface $http = null): ClientInterface
    {
        return new TracedHttpClient($http ?? Psr18ClientDiscovery::find());
    }

    /** The handler of `OpenAI\Factory::makeStreamHandler()` for this client, or null when the library has none. */
    private static function streamHandler(ClientInterface $http, TracedHttpClient $traced): ?Closure
    {
        if ($http instanceof GuzzleClient) {
            return static fn(RequestInterface $request): ResponseInterface => $traced->trace($request, static fn(RequestInterface $r): ResponseInterface => $http->send($r, ['stream' => true]));
        }
        if (in_array(self::SYMFONY_PSR18, [$http::class, ...array_values(class_parents($http) ?: [])], true)) { // an optional package: no `instanceof`
            return static fn(RequestInterface $request): ResponseInterface => $traced->sendRequest($request);
        }

        return null;
    }
}
