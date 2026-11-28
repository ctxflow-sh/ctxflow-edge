<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

use GuzzleHttp\Client as GuzzleClient;
use Http\Discovery\Psr18ClientDiscovery;
use OpenAI;
use OpenAI\Factory;
use Psr\Http\Client\ClientInterface;
use Psr\Http\Message\RequestInterface;
use Psr\Http\Message\ResponseInterface;

/**
 * Instrumentation of `openai-php/client` (an optional package: it is in `suggest`, never in `require`).
 *
 * Hook mechanism: the library takes any PSR-18 client in `Factory::withHttpClient()`, so ctxflow
 * decorates that client (`TracedHttpClient`) and reads the chat completion and Responses API calls
 * from the HTTP layer. It is plain PHP: no `ext-opentelemetry`, no patching, and it works with every
 * version of the library that has `withHttpClient()` (the HTTP bodies are the contract, not the
 * library classes). The cost is that the app builds its client through this class.
 *
 * ```php
 * $client = OpenAiInstrumentation::factory()->withApiKey($key)->make();
 * ```
 */
final class OpenAiInstrumentation
{
    /**
     * An `OpenAI\Factory` that sends through the traced client. Chain the usual `with*()` calls and `make()`.
     * Streamed calls (`createStreamed()`) work as before and are not traced.
     */
    public static function factory(?ClientInterface $http = null): Factory
    {
        $http ??= Psr18ClientDiscovery::find();
        $factory = OpenAI::factory()->withHttpClient(self::httpClient($http));
        if ($http instanceof GuzzleClient) { // the library builds this handler only for a bare Guzzle client
            $factory->withStreamHandler(static fn(RequestInterface $request): ResponseInterface => $http->send($request, ['stream' => true]));
        }

        return $factory;
    }

    /** Only the client, for libraries that build their own `OpenAI\Factory` (give it to `withHttpClient()`). */
    public static function httpClient(?ClientInterface $http = null): ClientInterface
    {
        return new TracedHttpClient($http ?? Psr18ClientDiscovery::find());
    }
}
