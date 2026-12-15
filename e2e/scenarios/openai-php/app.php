<?php

declare(strict_types=1);

/** An openai-php/client app: one agent turn with a chat completion and a streamed chat completion. */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

/** The value of a required environment variable. */
function requiredEnv(string $name): string
{
    $value = getenv($name);
    if ($value === false || $value === '') {
        throw new RuntimeException("$name is not set");
    }

    return $value;
}

Ctxflow::init();

$client = OpenAiInstrumentation::factory()
    ->withApiKey(requiredEnv('OPENAI_API_KEY'))
    ->withBaseUri(requiredEnv('OPENAI_BASE_URL'))
    ->make();

$question = 'How long is the warranty on the Aurora kettle?';
$messages = [['role' => 'user', 'content' => $question]];

conversation(fn() => agentTurn(function () use ($client, $messages): void {
    $chat = $client->chat()->create(['model' => 'gpt-4o-mini', 'messages' => $messages]);
    echo $chat->choices[0]->message->content, "\n";

    $stream = $client->chat()->createStreamed([
        'model' => 'gpt-4o-mini',
        'messages' => $messages,
        'stream_options' => ['include_usage' => true],
    ]);
    foreach ($stream as $response) {
        echo $response->choices[0]->delta->content ?? '';
    }
    echo "\n";
}, 'support-bot'), requiredEnv('CTXFLOW_E2E_CONVERSATION'), endUserId: requiredEnv('CTXFLOW_E2E_USER'));
// No shutdown call: the spans are flushed when the script ends.
