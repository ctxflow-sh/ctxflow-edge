<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Illuminate\Http\Client\RequestException;
use Prism\Prism\Contracts\Message;
use Prism\Prism\Enums\FinishReason;
use Prism\Prism\Providers\Anthropic\Handlers\StructuredStrategies\ToolStructuredStrategy;
use Prism\Prism\Structured\Response as StructuredResponse;
use Prism\Prism\Structured\Step as StructuredStep;
use Prism\Prism\Text\Response as TextResponse;
use Prism\Prism\Text\Step as TextStep;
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
    private const PROVIDER_NAMES = ['gemini' => 'gcp.gemini', 'xai' => 'x_ai'];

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
            $attributes['gen_ai.input.messages'] = self::json($input);
        }
        $instructions = array_values(array_filter(array_map(static fn(SystemMessage $m): array => ['type' => 'text', 'content' => $m->content], $systemPrompts), static fn(array $p): bool => $p['content'] !== ''));
        if ($instructions !== []) {
            $attributes['gen_ai.system_instructions'] = self::json($instructions);
        }

        return $attributes;
    }

    /**
     * The messages that a step sent. The structured handlers of Prism add the model's answer to the request
     * before they make the step, so a structured step ends with its own output: that one is left out.
     *
     * @return array<Message>
     */
    public static function inputMessages(TextStep|StructuredStep $step): array
    {
        $messages = $step->messages;
        $last = end($messages);
        if ($step instanceof StructuredStep && $last instanceof AssistantMessage && $last->content === $step->text) {
            array_pop($messages);
        }

        return $messages;
    }

    /**
     * The attributes of one LLM call, from its step (or, for a call without steps, from the response).
     * `gen_ai.usage.input_tokens` includes the cached input, as GenAI semconv says: Prism reports its
     * prompt tokens without the cache reads and writes (for every provider it maps), so they are added
     * back and also given as `gen_ai.usage.cache_read.input_tokens` and `gen_ai.usage.cache_write.input_tokens`.
     *
     * The id of a tool call is the one the model uses (`resultId`, the `call_id` of OpenAI Responses), else Prism's own.
     *
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function responseAttributes(TextStep|StructuredStep|TextResponse|StructuredResponse $call, string $providerKey = ''): array
    {
        $attributes = [];
        if ($call->meta->model !== '') {
            $attributes['gen_ai.response.model'] = $call->meta->model;
        }
        if ($call->meta->id !== '') {
            $attributes['gen_ai.response.id'] = $call->meta->id;
        }
        $usage = $call->usage;
        $attributes['gen_ai.usage.input_tokens'] = $usage->promptTokens + ($usage->cacheReadInputTokens ?? 0) + ($usage->cacheWriteInputTokens ?? 0);
        $attributes['gen_ai.usage.output_tokens'] = $usage->completionTokens;
        if ($usage->cacheReadInputTokens !== null) {
            $attributes['gen_ai.usage.cache_read.input_tokens'] = $usage->cacheReadInputTokens;
        }
        if ($usage->cacheWriteInputTokens !== null) {
            $attributes['gen_ai.usage.cache_write.input_tokens'] = $usage->cacheWriteInputTokens;
        }
        $reason = self::FINISH_REASONS[$call->finishReason->value] ?? $call->finishReason->value;
        $text = $call->text;
        $toolCalls = $call->toolCalls;
        $answer = null; // the answer of a structured call that is not in `text`
        if ($call instanceof StructuredStep || $call instanceof StructuredResponse) {
            $answer = $call->structured === null || $call->structured === [] ? null : self::json($call->structured);
            // Anthropic's tool strategy gets the answer as a call of a tool of its own that Prism never runs: it is
            // the answer (given once, below), not a tool call. The finish reason stays as the provider gave it.
            if (strtolower($providerKey) === 'anthropic') {
                $toolCalls = array_values(array_filter($toolCalls, static fn(ToolCall $c): bool => $c->name !== ToolStructuredStrategy::STRUCTURED_OUTPUT_TOOL_NAME));
            }
            if ($text !== '' && $answer !== null && json_decode($text, true) === $call->structured) {
                $answer = null; // `text` is the answer already
            }
        }
        $parts = [...self::textParts($text), ...self::textParts($answer ?? ''), ...self::toolCallParts($toolCalls)];
        if ($parts !== []) {
            $attributes['gen_ai.output.messages'] = self::json([['role' => 'assistant', 'parts' => $parts, 'finish_reason' => $reason]]);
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

            $error = json_decode($text, true);
            $error = is_array($error) && is_array($error['error'] ?? null) ? $error['error'] : [];

            return [self::nonEmpty($error['code'] ?? null) ?? self::nonEmpty($error['type'] ?? null) ?? (string) $e->response->status(), self::nonEmpty($error['message'] ?? null) ?? $e->getMessage()];
        }

        return [$e::class, $e->getMessage()];
    }

    /** Stable text for a span attribute (no escaping of Unicode or slashes). */
    public static function json(mixed $value): string
    {
        $text = json_encode($value, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PARTIAL_OUTPUT_ON_ERROR);

        return $text === false ? '[]' : $text;
    }

    private static function nonEmpty(mixed $value): ?string
    {
        return is_string($value) && $value !== '' ? $value : null;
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
                $out[] = ['role' => 'tool', 'parts' => array_values(array_map(static fn(ToolResult $r): array => ['type' => 'tool_call_response', 'id' => $r->toolCallResultId ?? $r->toolCallId, 'response' => is_string($r->result) ? $r->result : self::json($r->result)], $message->toolResults))];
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
        return array_values(array_map(static fn(ToolCall $c): array => ['type' => 'tool_call', 'id' => $c->resultId ?? $c->id, 'name' => $c->name, 'arguments' => is_string($c->arguments) ? $c->arguments : self::json($c->arguments)], $calls));
    }
}
