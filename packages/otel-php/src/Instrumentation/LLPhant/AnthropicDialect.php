<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use Ctxflow\Otel\Instrumentation\OpenAI\GenAi;
use Ctxflow\Otel\Instrumentation\OpenAI\GenAiDialect;
use Ctxflow\Otel\Instrumentation\OpenAI\Json;

/**
 * The Anthropic Messages API (`POST .../v1/messages`) as GenAI attributes. Token usage: `input_tokens` counts
 * the tokens read from and written to the cache too (GenAI semconv), the two cache counts have their own attributes.
 *
 * @internal
 */
final class AnthropicDialect implements GenAiDialect
{
    public function apiOf(string $path): ?string
    {
        return str_ends_with(rtrim($path, '/'), '/v1/messages') ? 'messages' : null;
    }

    public function operationOf(string $api): string
    {
        return 'chat';
    }

    public function isStreamed(string $api, array $body): bool
    {
        return ($body['stream'] ?? false) === true;
    }

    public function requestAttributes(string $api, array $body, string $host): array
    {
        $attributes = ['gen_ai.operation.name' => 'chat', 'gen_ai.provider.name' => 'anthropic'];
        $model = Json::str($body['model'] ?? null);
        if ($model !== null) {
            $attributes['gen_ai.request.model'] = $model;
        }
        $messages = [];
        foreach (Json::arr($body['messages'] ?? null) as $message) {
            $message = Json::arr($message);
            $messages[] = ['role' => Json::str($message['role'] ?? null) ?? 'user', 'parts' => self::parts($message['content'] ?? null)];
        }
        if ($messages !== []) {
            $attributes['gen_ai.input.messages'] = Json::encode($messages);
        }
        $system = implode("\n", array_map(static fn(array $p): string => is_string($p['content'] ?? null) ? $p['content'] : '', self::parts($body['system'] ?? null)));
        if ($system !== '') {
            $attributes['gen_ai.system_instructions'] = Json::encode([['type' => 'text', 'content' => $system]]);
        }

        return $attributes;
    }

    public function responseAttributes(string $api, array $body): array
    {
        $attributes = [];
        foreach (['gen_ai.response.model' => 'model', 'gen_ai.response.id' => 'id'] as $key => $field) {
            $value = Json::str($body[$field] ?? null);
            if ($value !== null) {
                $attributes[$key] = $value;
            }
        }
        $usage = Json::arr($body['usage'] ?? null);
        $input = Json::int($usage['input_tokens'] ?? null);
        $read = Json::int($usage['cache_read_input_tokens'] ?? null);
        $written = Json::int($usage['cache_creation_input_tokens'] ?? null);
        if ($input !== null) {
            $attributes['gen_ai.usage.input_tokens'] = $input + ($read ?? 0) + ($written ?? 0);
        }
        $output = Json::int($usage['output_tokens'] ?? null);
        if ($output !== null) {
            $attributes['gen_ai.usage.output_tokens'] = $output;
        }
        if ($read !== null) {
            $attributes['gen_ai.usage.cache_read.input_tokens'] = $read;
        }
        if ($written !== null) {
            $attributes['gen_ai.usage.cache_write.input_tokens'] = $written;
        }
        $parts = self::parts($body['content'] ?? null);
        $reason = Json::str($body['stop_reason'] ?? null);
        if ($parts !== []) {
            $attributes['gen_ai.output.messages'] = Json::encode([['role' => Json::str($body['role'] ?? null) ?? 'assistant', 'parts' => $parts, 'finish_reason' => $reason ?? '']]);
        }
        if ($reason !== null) {
            $attributes['gen_ai.response.finish_reasons'] = [$reason];
        }

        return $attributes;
    }

    public function errorCode(string $text): ?string
    {
        return GenAi::errorCode($text);
    }

    public function errorMessage(string $text): ?string
    {
        return GenAi::errorMessage($text);
    }

    /**
     * A string, or a list of content blocks (`text`, `tool_use`, `tool_result`), as GenAI message parts.
     * Images, documents and thinking blocks are not copied.
     *
     * @return list<array<string, mixed>>
     */
    private static function parts(mixed $content): array
    {
        if (is_string($content)) {
            return $content === '' ? [] : [['type' => 'text', 'content' => $content]];
        }
        $parts = [];
        foreach (Json::arr($content) as $block) {
            $block = Json::arr($block);
            $type = $block['type'] ?? null;
            if ($type === 'text' && Json::str($block['text'] ?? null) !== null) {
                $parts[] = ['type' => 'text', 'content' => $block['text']];
            } elseif ($type === 'tool_use') {
                $parts[] = ['type' => 'tool_call', 'id' => Json::str($block['id'] ?? null), 'name' => Json::str($block['name'] ?? null), 'arguments' => Json::encode($block['input'] ?? new \stdClass())];
            } elseif ($type === 'tool_result') {
                $parts[] = ['type' => 'tool_call_response', 'id' => Json::str($block['tool_use_id'] ?? null), 'response' => implode('', array_map(static fn(array $p): string => is_string($p['content'] ?? null) ? $p['content'] : '', self::parts($block['content'] ?? null)))];
            }
        }

        return $parts;
    }
}
