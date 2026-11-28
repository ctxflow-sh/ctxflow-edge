<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Ctxflow\Otel\Instrumentation\OpenAI\GenAi;
use Ctxflow\Otel\Instrumentation\OpenAI\Json;
use Illuminate\Http\Client\RequestException;
use Prism\Prism\Contracts\Message;
use Prism\Prism\Enums\FinishReason;
use Prism\Prism\Structured\Response as StructuredResponse;
use Prism\Prism\Text\Response as TextResponse;
use Prism\Prism\ValueObjects\Messages\AssistantMessage;
use Prism\Prism\ValueObjects\Messages\SystemMessage;
use Prism\Prism\ValueObjects\Messages\ToolResultMessage;
use Prism\Prism\ValueObjects\Messages\UserMessage;
use Prism\Prism\ValueObjects\ToolCall;
use Prism\Prism\ValueObjects\ToolResult;

/**
 * Maps the request and the response objects of Prism (not HTTP bodies, so one mapping serves every
 * Prism provider) to OpenTelemetry GenAI attributes. Pure functions; a part of another shape is left out.
 *
 * @internal
 */
final class PrismGenAi
{
    /** Prism provider keys that have another name in GenAI semconv (`gen_ai.provider.name`). */
    private const PROVIDER_NAMES = ['gemini' => 'gcp.gemini', 'mistral' => 'mistral_ai', 'xai' => 'x_ai'];

    /** Prism finish reasons with another spelling in GenAI semconv. */
    private const FINISH_REASONS = [
        FinishReason::ContentFilter->value => 'content_filter',
        FinishReason::ToolCalls->value => 'tool_calls',
    ];

    /**
     * @param array<Message> $messages
     * @param array<SystemMessage> $systemPrompts
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function requestAttributes(string $providerKey, string $model, array $systemPrompts, array $messages): array
    {
        $attributes = [
            'gen_ai.operation.name' => 'chat',
            'gen_ai.provider.name' => self::PROVIDER_NAMES[strtolower($providerKey)] ?? strtolower($providerKey),
        ];
        if ($model !== '') {
            $attributes['gen_ai.request.model'] = $model;
        }
        $input = self::messages($messages);
        if ($input !== []) {
            $attributes['gen_ai.input.messages'] = Json::encode($input);
        }
        $instructions = array_values(array_filter(array_map(static fn(SystemMessage $m): array => ['type' => 'text', 'content' => $m->content], $systemPrompts), static fn(array $p): bool => $p['content'] !== ''));
        if ($instructions !== []) {
            $attributes['gen_ai.system_instructions'] = Json::encode($instructions);
        }

        return $attributes;
    }

    /**
     * Usage is the sum over the steps of a tool loop, the model and id are those of the last step.
     *
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function responseAttributes(TextResponse|StructuredResponse $response): array
    {
        $attributes = [];
        if ($response->meta->model !== '') {
            $attributes['gen_ai.response.model'] = $response->meta->model;
        }
        if ($response->meta->id !== '') {
            $attributes['gen_ai.response.id'] = $response->meta->id;
        }
        $attributes['gen_ai.usage.input_tokens'] = $response->usage->promptTokens;
        $attributes['gen_ai.usage.output_tokens'] = $response->usage->completionTokens;
        $reason = self::FINISH_REASONS[$response->finishReason->value] ?? $response->finishReason->value;
        $parts = [...($response->text === '' ? [] : [['type' => 'text', 'content' => $response->text]]), ...self::toolCallParts($response->toolCalls)];
        if ($parts !== []) {
            $attributes['gen_ai.output.messages'] = Json::encode([['role' => 'assistant', 'parts' => $parts, 'finish_reason' => $reason]]);
        }
        $attributes['gen_ai.response.finish_reasons'] = [$reason];

        return $attributes;
    }

    /**
     * The error type and message of a failed call: for an HTTP error the provider error code of the body
     * (`error.code`, else `error.type`) or else the status; for anything else the exception class.
     *
     * @return array{string, string}
     */
    public static function error(\Throwable $e): array
    {
        if ($e instanceof RequestException) {
            $text = $e->response->body();

            return [GenAi::errorCode($text) ?? (string) $e->response->status(), GenAi::errorMessage($text) ?? $e->getMessage()];
        }

        return [$e::class, $e->getMessage()];
    }

    /**
     * @param array<Message> $messages
     * @return list<array{role: string, parts: list<array<string, mixed>>}>
     */
    private static function messages(array $messages): array
    {
        $out = [];
        foreach ($messages as $message) {
            if ($message instanceof UserMessage) {
                $out[] = ['role' => 'user', 'parts' => self::textParts($message->content)];
            } elseif ($message instanceof SystemMessage) {
                $out[] = ['role' => 'system', 'parts' => self::textParts($message->content)];
            } elseif ($message instanceof AssistantMessage) {
                $out[] = ['role' => 'assistant', 'parts' => [...self::textParts($message->content), ...self::toolCallParts($message->toolCalls)]];
            } elseif ($message instanceof ToolResultMessage) {
                $out[] = ['role' => 'tool', 'parts' => array_values(array_map(static fn(ToolResult $r): array => ['type' => 'tool_call_response', 'id' => $r->toolCallId, 'response' => is_string($r->result) ? $r->result : Json::encode($r->result)], $message->toolResults))];
            }
        }

        return $out;
    }

    /** @return list<array<string, mixed>> */
    private static function textParts(string $content): array
    {
        return $content === '' ? [] : [['type' => 'text', 'content' => $content]];
    }

    /**
     * @param array<ToolCall> $calls
     * @return list<array<string, mixed>>
     */
    private static function toolCallParts(array $calls): array
    {
        return array_values(array_map(static fn(ToolCall $c): array => ['type' => 'tool_call', 'id' => $c->id, 'name' => $c->name, 'arguments' => is_string($c->arguments) ? $c->arguments : Json::encode($c->arguments)], $calls));
    }
}
