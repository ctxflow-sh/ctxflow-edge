<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LaravelAi;

use Ctxflow\Otel\GenAi\GenAi;
use Ctxflow\Otel\GenAi\Json;
use Illuminate\Http\Client\RequestException;
use Laravel\Ai\Contracts\Agent;
use Laravel\Ai\Exceptions\StreamErrorException;
use Laravel\Ai\Gateway\StepResponse;
use Laravel\Ai\Messages\AssistantMessage;
use Laravel\Ai\Messages\Message;
use Laravel\Ai\Messages\ToolResultMessage;
use Laravel\Ai\Models\Conversation;
use Laravel\Ai\Providers\Provider;
use Laravel\Ai\Responses\Data\ToolCall;
use Laravel\Ai\Responses\Data\ToolResult;
use ReflectionClass;
use Stringable;
use Throwable;

/**
 * Maps the objects of laravel/ai (one shape for every provider it has) to OpenTelemetry GenAI attributes.
 * Pure functions; a part of another shape is left out. Attachments, reasoning text and vectors are not copied.
 *
 * @internal
 */
final class LaravelAiGenAi
{
    /** laravel/ai drivers with another name in GenAI semconv (`gen_ai.provider.name`). */
    private const PROVIDER_NAMES = [
        'azure' => 'azure.ai.openai',
        'bedrock' => 'aws.bedrock',
        'gemini' => 'gcp.gemini',
        'mistral' => 'mistral_ai',
        'xai' => 'x_ai',
    ];

    /** The provider behind a text or embeddings provider of laravel/ai: its driver, not the name of its config entry. */
    public static function providerName(object $provider): string
    {
        $driver = $provider instanceof Provider ? $provider->driver() : 'unknown';

        return self::PROVIDER_NAMES[$driver] ?? $driver;
    }

    /** The `name()` of the agent when it has one, else its class short name (`agent` for an anonymous class). */
    public static function agentName(Agent $agent): string
    {
        if (is_callable([$agent, 'name'])) {
            $name = $agent->name();
            if (is_string($name) && $name !== '') {
                return $name;
            }
        }
        $reflection = new ReflectionClass($agent);

        return $reflection->isAnonymous() ? 'agent' : $reflection->getShortName();
    }

    /** The key of the participant of a remembered conversation, when it has one. */
    public static function endUserId(?object $participant): ?string
    {
        if ($participant === null) {
            return null;
        }
        try {
            $key = (string) Conversation::participantKey($participant);
        } catch (Throwable) {
            return null;
        }

        return $key === '' ? null : $key;
    }

    /** The id the model gave to a tool call (the `call_id` of OpenAI Responses), else laravel/ai's own. */
    public static function callId(ToolCall $call): ?string
    {
        $id = $call->resultId ?? $call->id;

        return $id === '' ? null : $id;
    }

    /** @param array<mixed> $arguments */
    public static function arguments(array $arguments): string
    {
        return $arguments === [] ? '{}' : Json::encode($arguments);
    }

    public static function text(mixed $value): string
    {
        return is_string($value) || $value instanceof Stringable ? (string) $value : Json::encode($value);
    }

    /**
     * @param array<mixed> $messages the messages of the step (`Message` objects, or what `Message::tryFrom()` takes)
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function requestAttributes(string $provider, string $model, string $instructions, array $messages): array
    {
        $attributes = ['gen_ai.operation.name' => 'chat', 'gen_ai.provider.name' => $provider, 'gen_ai.request.model' => $model];
        if ($instructions !== '') {
            $attributes['gen_ai.system_instructions'] = Json::encode([['type' => 'text', 'content' => $instructions]]);
        }
        $input = [];
        foreach ($messages as $message) {
            $input[] = self::message(Message::tryFrom($message));
        }
        if ($input !== []) {
            $attributes['gen_ai.input.messages'] = Json::encode($input);
        }

        return $attributes;
    }

    /**
     * The attributes of the answer of one step. laravel/ai counts the cached input in the input tokens,
     * as GenAI semconv does. The cache and reasoning counts are given only when they are not zero.
     *
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function responseAttributes(StepResponse $response): array
    {
        $attributes = [];
        $model = $response->meta->model;
        if ($model !== null && $model !== '') {
            $attributes['gen_ai.response.model'] = $model;
        }
        $usage = $response->usage;
        $attributes['gen_ai.usage.input_tokens'] = $usage->inputTokens;
        $attributes['gen_ai.usage.output_tokens'] = $usage->outputTokens;
        foreach ([
            'gen_ai.usage.cache_read.input_tokens' => $usage->cacheReadInputTokens,
            'gen_ai.usage.cache_write.input_tokens' => $usage->cacheWriteInputTokens,
            'gen_ai.usage.reasoning.output_tokens' => $usage->reasoningTokens,
        ] as $key => $count) {
            if ($count > 0) {
                $attributes[$key] = $count;
            }
        }
        $reason = $response->finishReason->value;
        $parts = [...self::textParts($response->text), ...self::toolCallParts($response->toolCalls)];
        if ($parts !== []) {
            $attributes['gen_ai.output.messages'] = Json::encode([['role' => 'assistant', 'parts' => $parts, 'finish_reason' => $reason]]);
        }
        $attributes['gen_ai.response.finish_reasons'] = [$reason];

        return $attributes;
    }

    /**
     * The error type and message of a failed request: for an HTTP error (also the one behind a laravel/ai
     * exception) the provider error code of the body, or else the status; for an error event of a stream its
     * code; for anything else the exception class.
     *
     * @return array{string, string, bool} type, message and whether the provider answered with the error
     */
    public static function error(Throwable $e): array
    {
        for ($cause = $e; $cause !== null; $cause = $cause->getPrevious()) {
            if ($cause instanceof RequestException) {
                $body = $cause->response->body();

                return [GenAi::errorCode($body) ?? (string) $cause->response->status(), GenAi::errorMessage($body) ?? $cause->getMessage(), true];
            }
        }
        if ($e instanceof StreamErrorException && $e->error !== null) {
            return [$e->error->type, $e->error->message, true];
        }

        return [$e::class, $e->getMessage(), false];
    }

    /** @return array{role: string, parts: list<array<string, mixed>>} */
    private static function message(Message $message): array
    {
        if ($message instanceof ToolResultMessage) {
            return ['role' => 'tool', 'parts' => array_values($message->toolResults->map(static fn(ToolResult $r): array => [
                'type' => 'tool_call_response',
                'id' => $r->resultId ?? $r->id,
                'response' => self::text($r->result),
            ])->all())];
        }
        $calls = $message instanceof AssistantMessage ? array_values($message->toolCalls->all()) : [];

        return ['role' => $message->role->value, 'parts' => [...self::textParts($message->content ?? ''), ...self::toolCallParts($calls)]];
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
        return array_values(array_map(static fn(ToolCall $c): array => [
            'type' => 'tool_call',
            'id' => self::callId($c),
            'name' => $c->name,
            'arguments' => self::arguments($c->arguments),
        ], $calls));
    }
}
