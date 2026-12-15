<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

/**
 * Maps an OpenAI request and response body to OpenTelemetry GenAI attributes (semconv
 * `gen_ai.*`: operation, provider, model, token usage, input and output messages). Pure functions;
 * a field that is missing or of another shape is left out.
 *
 * @internal
 */
final class GenAi
{
    public const API_CHAT = 'chat/completions';
    public const API_RESPONSES = 'responses';
    public const API_EMBEDDINGS = 'embeddings';

    /** Which instrumented API a request path calls (`.../chat/completions`, `.../responses`, `.../embeddings`), or null. */
    public static function apiOf(string $path): ?string
    {
        foreach ([self::API_CHAT, self::API_RESPONSES, self::API_EMBEDDINGS] as $api) {
            if (str_ends_with(rtrim($path, '/'), '/' . $api)) {
                return $api;
            }
        }

        return null;
    }

    /** `azure.ai.openai` for an Azure OpenAI host, else `openai` (the GenAI semconv provider names). */
    public static function providerOf(string $host): string
    {
        $host = strtolower($host);
        foreach (['.openai.azure.com', '.cognitiveservices.azure.com'] as $suffix) {
            if (str_ends_with($host, $suffix)) {
                return 'azure.ai.openai';
            }
        }

        return 'openai';
    }

    /**
     * @param array<mixed> $body request body
     * @param string $provider `gen_ai.provider.name`, see `providerOf()`
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function requestAttributes(string $api, array $body, string $provider = 'openai'): array
    {
        $attributes = ['gen_ai.operation.name' => self::operationOf($api), 'gen_ai.provider.name' => $provider];
        $model = Json::str($body['model'] ?? null);
        if ($model !== null) {
            $attributes['gen_ai.request.model'] = $model;
        }
        if ($api === self::API_EMBEDDINGS) { // the texts to embed are not copied
            return $attributes;
        }
        $messages = $api === self::API_CHAT ? self::chatMessages($body['messages'] ?? null) : self::responsesInput($body['input'] ?? null);
        if ($messages !== []) {
            $attributes['gen_ai.input.messages'] = Json::encode($messages);
        }
        $instructions = Json::str($body['instructions'] ?? null);
        if ($api === self::API_RESPONSES && $instructions !== null) {
            $attributes['gen_ai.system_instructions'] = Json::encode([['type' => 'text', 'content' => $instructions]]);
        }

        return $attributes;
    }

    /** The GenAI operation of an API: `chat`, or `embeddings`. */
    public static function operationOf(string $api): string
    {
        return $api === self::API_EMBEDDINGS ? 'embeddings' : 'chat';
    }

    /**
     * @param array<mixed> $body response body
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function responseAttributes(string $api, array $body): array
    {
        $chat = $api === self::API_CHAT;
        $embeddings = $api === self::API_EMBEDDINGS;
        $attributes = [];
        foreach (['gen_ai.response.model' => 'model', 'gen_ai.response.id' => 'id'] as $key => $field) {
            $value = Json::str($body[$field] ?? null);
            if ($value !== null) {
                $attributes[$key] = $value;
            }
        }
        $usage = Json::arr($body['usage'] ?? null);
        $tokens = ['gen_ai.usage.input_tokens' => $chat || $embeddings ? 'prompt_tokens' : 'input_tokens', 'gen_ai.usage.output_tokens' => $chat ? 'completion_tokens' : 'output_tokens'];
        foreach ($tokens as $key => $field) {
            $count = Json::int($usage[$field] ?? null);
            if ($count !== null) {
                $attributes[$key] = $count;
            }
        }
        if ($embeddings) { // the vectors in `data` are never copied
            return $attributes;
        }
        [$messages, $reasons] = $chat ? self::chatOutput($body['choices'] ?? null) : self::responsesOutput($body);
        if ($messages !== []) {
            $attributes['gen_ai.output.messages'] = Json::encode($messages);
        }
        if ($reasons !== []) {
            $attributes['gen_ai.response.finish_reasons'] = $reasons;
        }

        return $attributes;
    }

    /** The provider message of an error body (`{"error": {"message": ...}}`), if any. */
    public static function errorMessage(string $text): ?string
    {
        return Json::str(self::errorObject($text)['message'] ?? null);
    }

    /** The provider error code of an error body: `error.code`, else `error.type`; null when it has neither. */
    public static function errorCode(string $text): ?string
    {
        $error = self::errorObject($text);

        return Json::str($error['code'] ?? null) ?? Json::str($error['type'] ?? null);
    }

    /** @return array<mixed> */
    private static function errorObject(string $text): array
    {
        return Json::arr((Json::decode($text) ?? [])['error'] ?? null);
    }

    /**
     * @return list<array{role: string, parts: list<array<string, mixed>>}>
     */
    private static function chatMessages(mixed $messages): array
    {
        $out = [];
        foreach (Json::arr($messages) as $message) {
            $message = Json::arr($message);
            $role = Json::str($message['role'] ?? null) ?? 'user';
            if ($role === 'tool') {
                $parts = [['type' => 'tool_call_response', 'id' => Json::str($message['tool_call_id'] ?? null), 'response' => self::contentText($message['content'] ?? null)]];
            } else {
                $parts = [...self::textParts($message['content'] ?? null), ...self::textParts($message['refusal'] ?? null), ...self::toolCallParts($message['tool_calls'] ?? null)];
            }
            $out[] = ['role' => $role, 'parts' => $parts];
        }

        return $out;
    }

    /**
     * @return list<array{role: string, parts: list<array<string, mixed>>}>
     */
    private static function responsesInput(mixed $input): array
    {
        if (is_string($input)) {
            return $input === '' ? [] : [['role' => 'user', 'parts' => [['type' => 'text', 'content' => $input]]]];
        }
        $out = [];
        foreach (Json::arr($input) as $item) {
            $item = Json::arr($item);
            $role = Json::str($item['role'] ?? null);
            if ($role !== null) { // `message` items; the other item types (tool outputs, references) are not mapped
                $out[] = ['role' => $role, 'parts' => self::textParts($item['content'] ?? null)];
            }
        }

        return $out;
    }

    /**
     * @return array{list<array{role: string, parts: list<array<string, mixed>>, finish_reason: string}>, list<string>}
     */
    private static function chatOutput(mixed $choices): array
    {
        $messages = [];
        $reasons = [];
        foreach (Json::arr($choices) as $choice) {
            $choice = Json::arr($choice);
            $message = Json::arr($choice['message'] ?? null);
            $reason = Json::str($choice['finish_reason'] ?? null) ?? '';
            $parts = [...self::textParts($message['content'] ?? null), ...self::textParts($message['refusal'] ?? null), ...self::toolCallParts($message['tool_calls'] ?? null)];
            if ($parts === [] && $reason === '') { // a stream closed before any content
                continue;
            }
            $messages[] = ['role' => Json::str($message['role'] ?? null) ?? 'assistant', 'parts' => $parts, 'finish_reason' => $reason];
            if ($reason !== '') {
                $reasons[] = $reason;
            }
        }

        return [$messages, $reasons];
    }

    /**
     * @param array<mixed> $body
     * @return array{list<array{role: string, parts: list<array<string, mixed>>, finish_reason: string}>, list<string>}
     */
    private static function responsesOutput(array $body): array
    {
        $status = Json::str($body['status'] ?? null);
        $reason = $status === 'completed' ? 'stop' : (Json::str(Json::arr($body['incomplete_details'] ?? null)['reason'] ?? null) ?? $status ?? ''); // no status (a stream closed early): no reason
        $parts = [];
        foreach (Json::arr($body['output'] ?? null) as $item) {
            $item = Json::arr($item);
            if (($item['type'] ?? null) === 'function_call') {
                $parts[] = ['type' => 'tool_call', 'id' => Json::str($item['call_id'] ?? null), 'name' => Json::str($item['name'] ?? null), 'arguments' => Json::str($item['arguments'] ?? null)];
            } else {
                $parts = [...$parts, ...self::textParts($item['content'] ?? null)];
            }
        }

        return $parts === [] ? [[], []] : [[['role' => 'assistant', 'parts' => $parts, 'finish_reason' => $reason]], $reason === '' ? [] : [$reason]];
    }

    /**
     * A string, or a list of parts (`{type: text|input_text|output_text, text}` or `{type: refusal, refusal}`), as text parts.
     * A refusal is the text the model said to refuse.
     *
     * @return list<array<string, mixed>>
     */
    private static function textParts(mixed $content): array
    {
        if (is_string($content)) {
            return $content === '' ? [] : [['type' => 'text', 'content' => $content]];
        }
        $parts = [];
        foreach (Json::arr($content) as $part) {
            $part = Json::arr($part);
            $text = Json::str($part['text'] ?? null) ?? Json::str($part['refusal'] ?? null);
            if ($text !== null) { // images, audio and files are not copied
                $parts[] = ['type' => 'text', 'content' => $text];
            }
        }

        return $parts;
    }

    private static function contentText(mixed $content): string
    {
        return implode('', array_map(static fn(array $p): string => is_string($p['content'] ?? null) ? $p['content'] : '', self::textParts($content)));
    }

    /**
     * @return list<array<string, mixed>>
     */
    private static function toolCallParts(mixed $calls): array
    {
        $parts = [];
        foreach (Json::arr($calls) as $call) {
            $call = Json::arr($call);
            $function = Json::arr($call['function'] ?? null);
            $parts[] = ['type' => 'tool_call', 'id' => Json::str($call['id'] ?? null), 'name' => Json::str($function['name'] ?? null), 'arguments' => Json::str($function['arguments'] ?? null)];
        }

        return $parts;
    }
}
