<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use GuzzleHttp\Client as GuzzleClient;
use Psr\Http\Client\ClientInterface;
use Psr\Http\Message\RequestInterface;
use Psr\Http\Message\ResponseInterface;

/**
 * A PSR-18 view of a Guzzle client that, unlike `GuzzleClient::sendRequest()` (which turns redirects off),
 * follows redirects as `request()` does, and returns every status as a response. Under the traced client it makes
 * a followed redirect one span that ends with the final answer. Use it only where the library itself follows
 * redirects (`OllamaChat`): the OpenAI-compatible clients of LLPhant go through PSR-18 and never follow them.
 *
 * @internal
 */
final class FollowingClient implements ClientInterface
{
    public function __construct(private readonly GuzzleClient $guzzle) {}

    public function sendRequest(RequestInterface $request): ResponseInterface
    {
        return $this->guzzle->send($request, ['http_errors' => false]);
    }
}
