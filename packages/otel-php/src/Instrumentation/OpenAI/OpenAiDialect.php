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
    public function __construct(private readonly string $provider = 'openai') {}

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
        return ($body['stream'] ?? false) === true;
    }

    /** @param array<mixed> $body */
    public function requestAttributes(string $api, array $body): array
    {
        return GenAi::requestAttributes($api, $body, $this->provider);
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
