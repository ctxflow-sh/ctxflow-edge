<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

/**
 * The OpenAI API (chat completions, Responses, embeddings), and the providers that speak the same wire
 * format under another `gen_ai.provider.name` (Mistral, Gemini's OpenAI-compatible endpoint).
 *
 * @internal
 */
final class OpenAiDialect implements GenAiDialect
{
    /** @param string|null $provider `gen_ai.provider.name`; null: `openai`, or `azure.ai.openai` by the host of the request */
    public function __construct(private readonly ?string $provider = null) {}

    public function apiOf(string $path): ?string
    {
        return GenAi::apiOf($path);
    }

    public function operationOf(string $api): string
    {
        return GenAi::operationOf($api);
    }

    /** @param array<mixed> $body */
    public function isStreamed(string $api, array $body): bool
    {
        return false; // a streamed chat or Responses call is traced from its events
    }

    /** @param array<mixed> $body */
    public function requestAttributes(string $api, array $body, string $host): array
    {
        return GenAi::requestAttributes($api, $body, $this->provider ?? GenAi::providerOf($host));
    }

    /** @param array<mixed> $body */
    public function responseAttributes(string $api, array $body): array
    {
        return GenAi::responseAttributes($api, $body);
    }

    public function errorCode(string $text): ?string
    {
        return GenAi::errorCode($text);
    }

    public function errorMessage(string $text): ?string
    {
        return GenAi::errorMessage($text);
    }
}
