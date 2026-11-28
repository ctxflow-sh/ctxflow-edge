<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Neuron;

use Ctxflow\Otel\Instrumentation\OpenAI\Json;
use NeuronAI\Chat\Enums\MessageRole;
use NeuronAI\Chat\Messages\Message;
use NeuronAI\Chat\Messages\ToolCallMessage;
use NeuronAI\Chat\Messages\ToolResultMessage;
use NeuronAI\Providers\AIProviderInterface;
use NeuronAI\Tools\ToolCall;
use NeuronAI\Tools\ToolOutput;

/**
 * Maps Neuron AI messages, tool calls and providers to OpenTelemetry GenAI attributes (semconv
 * `gen_ai.*`). Pure functions; a field that is missing is left out. Neuron normalizes every provider
 * to its own `Message` and `Usage`, so one mapping serves all of them.
 *
 * @internal
 */
final class NeuronGenAi
{
    /** `gen_ai.provider.name` by short class name of a provider (the class itself, then its parents). */
    private const PROVIDERS = [
        'OpenAI' => 'openai',
        'OpenAILike' => 'openai',
        'AzureOpenAI' => 'azure.ai.openai',
        'Anthropic' => 'anthropic',
        'AnthropicVertex' => 'gcp.vertex_ai',
        'Gemini' => 'gcp.gemini',
        'GeminiVertex' => 'gcp.vertex_ai',
        'Mistral' => 'mistral_ai',
        'Cohere' => 'cohere',
        'Deepseek' => 'deepseek',
        'Grok' => 'x_ai',
        'BedrockRuntime' => 'aws.bedrock',
        'Ollama' => 'ollama',
    ];

    public static function providerName(AIProviderInterface $provider): string
    {
        foreach ([$provider::class, ...array_values(class_parents($provider) ?: [])] as $class) {
            $short = substr(strrchr('\\' . $class, '\\') ?: '', 1);
            if (isset(self::PROVIDERS[$short])) {
                return self::PROVIDERS[$short];
            }
        }

        return strtolower(substr(strrchr('\\' . $provider::class, '\\') ?: '', 1)) ?: 'unknown';
    }

    /**
     * @param list<Message> $input the conversation sent to the model
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function requestAttributes(string $provider, string $model, array $input, ?string $instructions): array
    {
        $attributes = ['gen_ai.operation.name' => 'chat', 'gen_ai.provider.name' => $provider, 'gen_ai.request.model' => $model];
        $messages = self::messages($input);
        if ($messages !== []) {
            $attributes['gen_ai.input.messages'] = Json::encode($messages);
        }
        if ($instructions !== null && $instructions !== '') {
            $attributes['gen_ai.system_instructions'] = Json::encode([['type' => 'text', 'content' => $instructions]]);
        }

        return $attributes;
    }

    /**
     * @param string|null $body raw body of the provider answer (null when the call was streamed)
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function responseAttributes(Message $message, ?string $body): array
    {
        $attributes = [];
        $decoded = $body === null ? [] : (Json::decode($body) ?? []);
        foreach (['gen_ai.response.model' => 'model', 'gen_ai.response.id' => 'id'] as $key => $field) {
            $value = Json::str($decoded[$field] ?? null);
            if ($value !== null) {
                $attributes[$key] = $value;
            }
        }
        $usage = $message->getUsage();
        if ($usage !== null) {
            $attributes['gen_ai.usage.input_tokens'] = $usage->inputTokens;
            $attributes['gen_ai.usage.output_tokens'] = $usage->outputTokens;
        }
        $parts = self::parts($message);
        if ($parts !== []) {
            // The provider's stop reason; when it gave none, "tool_calls" for a call the model asked for, else "stop".
            $reason = self::stopReason($message) ?? ($message instanceof ToolCallMessage ? 'tool_calls' : 'stop');
            $attributes['gen_ai.output.messages'] = Json::encode([['role' => 'assistant', 'parts' => $parts, 'finish_reason' => $reason]]);
            $attributes['gen_ai.response.finish_reasons'] = [$reason];
        }

        return $attributes;
    }

    /**
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public static function toolAttributes(ToolCall $call): array
    {
        $attributes = ['gen_ai.operation.name' => 'execute_tool', 'gen_ai.tool.name' => $call->getName(), 'gen_ai.tool.type' => 'function'];
        $id = $call->getCallId();
        if ($id !== null && $id !== '') {
            $attributes['gen_ai.tool.call.id'] = $id;
        }
        $description = $call->getDescription();
        if ($description !== null && $description !== '') {
            $attributes['gen_ai.tool.description'] = $description;
        }
        $attributes['gen_ai.tool.call.arguments'] = self::arguments($call);

        return $attributes;
    }

    /** The text of a settled tool call result, or null when it never ran. */
    public static function toolResult(ToolCall $call): ?string
    {
        return $call->hasResult() ? (string) $call->getResult() : null;
    }

    /** Whether the tool reported its own failure (`ToolOutput::error()`). */
    public static function toolFailed(ToolCall $call): bool
    {
        if (!$call->hasResult()) {
            return false;
        }
        $result = $call->getResult();

        return $result instanceof ToolOutput && $result->isError();
    }

    /**
     * @param list<Message> $messages
     * @return list<array{role: string, parts: list<array<string, mixed>>}>
     */
    private static function messages(array $messages): array
    {
        $out = [];
        foreach ($messages as $message) {
            $out[] = ['role' => self::role($message), 'parts' => self::parts($message)];
        }

        return $out;
    }

    private static function role(Message $message): string
    {
        if ($message instanceof ToolResultMessage) {
            return 'tool';
        }

        return match ($message->getRole()) {
            MessageRole::MODEL->value => 'assistant',
            MessageRole::DEVELOPER->value => 'system',
            default => $message->getRole(),
        };
    }

    /**
     * @return list<array<string, mixed>>
     */
    private static function parts(Message $message): array
    {
        if ($message instanceof ToolResultMessage) {
            return array_values(array_map(
                static fn(ToolCall $call): array => ['type' => 'tool_call_response', 'id' => $call->getCallId(), 'response' => self::toolResult($call)],
                $message->getToolCalls(),
            ));
        }
        $parts = [];
        foreach ($message->getTextBlocks() as $block) {
            if ($block->content !== '') { // images, audio, files and reasoning are not copied
                $parts[] = ['type' => 'text', 'content' => $block->content];
            }
        }
        if ($message instanceof ToolCallMessage) {
            foreach ($message->getToolCalls() as $call) {
                $parts[] = ['type' => 'tool_call', 'id' => $call->getCallId(), 'name' => $call->getName(), 'arguments' => self::arguments($call)];
            }
        }

        return $parts;
    }

    private static function arguments(ToolCall $call): string
    {
        $inputs = $call->getInputs();

        return $inputs === [] ? '{}' : Json::encode($inputs);
    }

    private static function stopReason(Message $message): ?string
    {
        $reason = $message->getMetadata('stop_reason');

        return Json::str($reason);
    }
}
