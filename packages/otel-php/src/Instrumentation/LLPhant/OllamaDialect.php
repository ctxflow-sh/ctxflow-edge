<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use Ctxflow\Otel\Instrumentation\OpenAI\GenAiDialect;
use Ctxflow\Otel\Instrumentation\OpenAI\Json;

/**
 * The Ollama native API (`POST .../api/chat`, `POST .../api/embed`) as GenAI attributes. Token usage is
 * `prompt_eval_count` (input) and `eval_count` (output). Ollama answers an error with `{"error": "<message>"}`.
 *
 * @internal
 */
final class OllamaDialect implements GenAiDialect
{
    public function apiOf(string $path): ?string
    {
        $path = rtrim($path, '/');
        foreach (['chat', 'embed'] as $api) {
            if (str_ends_with($path, '/' . $api)) {
                return $api;
            }
        }

        return null;
    }

    public function operationOf(string $api): string
    {
        return $api === 'embed' ? 'embeddings' : 'chat';
    }

    public function isStreamed(string $api, array $body): bool
    {
        return $api === 'chat' && ($body['stream'] ?? true) !== false; // Ollama streams unless told not to
    }

    public function requestAttributes(string $api, array $body, string $host): array
    {
        $attributes = ['gen_ai.operation.name' => $this->operationOf($api), 'gen_ai.provider.name' => 'ollama'];
        $model = Json::str($body['model'] ?? null);
        if ($model !== null) {
            $attributes['gen_ai.request.model'] = $model;
        }
        $messages = [];
        $system = [];
        foreach ($api === 'chat' ? Json::arr($body['messages'] ?? null) : [] as $message) {
            $message = Json::arr($message);
            $role = Json::str($message['role'] ?? null) ?? 'user';
            $content = Json::str($message['content'] ?? null);
            if ($role === 'system') {
                $system[] = $content ?? '';
                continue;
            }
            $parts = $role === 'tool'
                ? [['type' => 'tool_call_response', 'id' => Json::str($message['tool_call_id'] ?? null), 'response' => $content ?? '']]
                : [...($content === null ? [] : [['type' => 'text', 'content' => $content]]), ...self::toolCalls($message['tool_calls'] ?? null)];
            $messages[] = ['role' => $role, 'parts' => $parts];
        }
        if ($messages !== []) {
            $attributes['gen_ai.input.messages'] = Json::encode($messages);
        }
        if ($system !== []) {
            $attributes['gen_ai.system_instructions'] = Json::encode([['type' => 'text', 'content' => implode("\n", $system)]]);
        }

        return $attributes;
    }

    public function responseAttributes(string $api, array $body): array
    {
        $attributes = [];
        $model = Json::str($body['model'] ?? null);
        if ($model !== null) {
            $attributes['gen_ai.response.model'] = $model;
        }
        $input = Json::int($body['prompt_eval_count'] ?? null);
        if ($input !== null) {
            $attributes['gen_ai.usage.input_tokens'] = $input;
        }
        $output = Json::int($body['eval_count'] ?? null);
        if ($output !== null && $api === 'chat') {
            $attributes['gen_ai.usage.output_tokens'] = $output;
        }
        if ($api !== 'chat') { // the vectors in `embeddings` are never copied
            return $attributes;
        }
        $message = Json::arr($body['message'] ?? null);
        $content = Json::str($message['content'] ?? null);
        $parts = [...($content === null ? [] : [['type' => 'text', 'content' => $content]]), ...self::toolCalls($message['tool_calls'] ?? null)];
        $reason = Json::str($body['done_reason'] ?? null);
        if ($parts !== []) {
            $attributes['gen_ai.output.messages'] = Json::encode([['role' => Json::str($message['role'] ?? null) ?? 'assistant', 'parts' => $parts, 'finish_reason' => $reason ?? '']]);
        }
        if ($reason !== null) {
            $attributes['gen_ai.response.finish_reasons'] = [$reason];
        }

        return $attributes;
    }

    public function errorCode(string $text): ?string
    {
        return null; // Ollama has no error code: the HTTP status is the error type
    }

    public function errorMessage(string $text): ?string
    {
        return Json::str((Json::decode($text) ?? [])['error'] ?? null);
    }

    /**
     * @return list<array<string, mixed>>
     */
    private static function toolCalls(mixed $calls): array
    {
        $parts = [];
        foreach (Json::arr($calls) as $call) {
            $function = Json::arr(Json::arr($call)['function'] ?? null);
            $parts[] = ['type' => 'tool_call', 'id' => Json::str(Json::arr($call)['id'] ?? null), 'name' => Json::str($function['name'] ?? null), 'arguments' => Json::encode($function['arguments'] ?? new \stdClass())];
        }

        return $parts;
    }
}
