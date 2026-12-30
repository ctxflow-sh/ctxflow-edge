<?php

declare(strict_types=1);

/**
 * The `openai_chat` step of the PHP driver: a call with the real openai-php/client, built by the instrumentation, to
 * the stub. Returns the function that plays a step.
 */

use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;

/** The streams the steps have read: they stay alive until the script ends. */
final class KeptStreams
{
    /** @var list<iterable<mixed>> */
    public static array $all = [];
}

/**
 * Read a streamed response to its end, as an app does, and keep it alive until the script ends (an app often holds
 * the stream in a variable): the span of the call must be over when the stream is, not when the object is dropped.
 *
 * @param iterable<mixed> $stream
 */
function drain(iterable $stream): void
{
    KeptStreams::$all[] = $stream;
    foreach ($stream as $_) {
    }
}

/**
 * @param array<mixed> $step
 */
return static function (array $step, string $baseUri): void {
    $text = static fn(mixed $value): string => is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
    $client = OpenAiInstrumentation::factory()->withApiKey('sk-conformance')->withBaseUri($baseUri)->make();
    $model = $text($step['model']);
    $system = isset($step['system']) ? $text($step['system']) : null;
    $prompt = $text($step['prompt']);
    $streamed = ($step['stream'] ?? false) === true;
    try {
        if (($step['api'] ?? 'chat') === 'responses') {
            $parameters = ['model' => $model, 'input' => $prompt] + ($system === null ? [] : ['instructions' => $system]);
            if ($streamed) {
                drain($client->responses()->createStreamed($parameters));
            } else {
                $client->responses()->create($parameters);
            }
        } else {
            $messages = $system === null ? [] : [['role' => 'system', 'content' => $system]];
            $parameters = ['model' => $model, 'messages' => [...$messages, ['role' => 'user', 'content' => $prompt]]];
            if ($streamed) {
                drain($client->chat()->createStreamed($parameters + (($step['include_usage'] ?? false) === true ? ['stream_options' => ['include_usage' => true]] : [])));
            } else {
                $client->chat()->create($parameters);
            }
        }
    } catch (Throwable $e) {
        // The exception the app sees is the library's own, untouched by the instrumentation.
        if (($step['expect_error'] ?? false) !== true || !str_starts_with($e::class, 'OpenAI\\Exceptions\\')) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the call had to fail');
    }
};
