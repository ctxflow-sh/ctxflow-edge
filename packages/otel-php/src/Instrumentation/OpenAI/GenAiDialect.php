<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

/**
 * What the traced HTTP client needs to know about one provider API: which request paths it traces and how
 * its request and response bodies map to GenAI attributes. `$api` is an opaque name returned by `apiOf()`.
 *
 * @internal
 */
interface GenAiDialect
{
    /** Which traced API a request path calls, or null for any other path. */
    public function apiOf(string $path): ?string;

    /** The GenAI operation of an API (`chat`, `embeddings`). */
    public function operationOf(string $api): string;

    /**
     * Whether the request is a streamed one that this dialect cannot trace: the call passes through untouched.
     * (The OpenAI dialect traces its streams, see `StreamedGenAi`.)
     *
     * @param array<mixed> $body request body
     */
    public function isStreamed(string $api, array $body): bool;

    /**
     * @param array<mixed> $body request body
     * @param string $host the host of the request (the OpenAI dialect tells Azure from OpenAI by it)
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public function requestAttributes(string $api, array $body, string $host): array;

    /**
     * @param array<mixed> $body response body
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public function responseAttributes(string $api, array $body): array;

    /** The provider error code (else type) of an error body, or null. */
    public function errorCode(string $text): ?string;

    /** The provider message of an error body, or null. */
    public function errorMessage(string $text): ?string;
}
