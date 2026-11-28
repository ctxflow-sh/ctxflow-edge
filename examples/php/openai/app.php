<?php

declare(strict_types=1);

/**
 * An agent that calls OpenAI with openai-php/client; ctxflow traces the calls. From the repository root:
 *   composer install --working-dir=examples/php
 *   php -S 127.0.0.1:8089 examples/php/openai/stub.php &      # offline stub; skip it to call OpenAI
 *   OPENAI_BASE_URI=http://127.0.0.1:8089/v1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
 *     OTEL_SERVICE_NAME=php-openai php examples/php/openai/app.php
 * With a real key: set OPENAI_API_KEY and leave OPENAI_BASE_URI unset.
 */

require __DIR__ . '/../vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

Ctxflow::init();

// The only ctxflow line for the library: the factory sends through a traced HTTP client.
$factory = OpenAiInstrumentation::factory()->withApiKey(getenv('OPENAI_API_KEY') ?: 'sk-stub');
$baseUri = getenv('OPENAI_BASE_URI');
$client = ($baseUri === false || $baseUri === '' ? $factory : $factory->withBaseUri($baseUri))->make();

foreach (['How long is the warranty on the Aurora kettle?', 'And can I return it?'] as $turn => $question) {
    // agentTurn() is one agent turn: the core makes the turn of the conversation from its span.
    conversation(fn() => agentTurn(function () use ($client, $question): void {
        $chat = $client->chat()->create(['model' => 'gpt-4o-mini', 'messages' => [['role' => 'user', 'content' => $question]]]);
        echo $chat->choices[0]->message->content, "\n";
        $reply = $client->responses()->create(['model' => 'gpt-4o-mini', 'input' => $question]);
        echo $reply->outputText ?? '', "\n";
    }, 'support-bot'), 'conv-openai-1', userId: 'u1', turn: $turn);
}
// No shutdown call: the spans are flushed when the script ends.
