<?php

declare(strict_types=1);

/**
 * An agent that chats with LLPhant, with a tool the model calls; ctxflow traces the chat and the tool.
 * From the repository root:
 *   composer install --working-dir=examples/php/llphant
 *   php -S 127.0.0.1:8090 examples/php/llphant/stub.php &     # offline stub; skip it to call OpenAI
 *   OPENAI_BASE_URL=http://127.0.0.1:8090/v1 OPENAI_API_KEY=sk-stub OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
 *     OTEL_SERVICE_NAME=php-llphant php examples/php/llphant/app.php
 * With a real key: set OPENAI_API_KEY and leave OPENAI_BASE_URL unset.
 */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\LLPhant\LlphantInstrumentation;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use LLPhant\Chat\FunctionInfo\Parameter;
use LLPhant\Chat\OpenAIChat;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

/** The tool of the app: LLPhant calls `lookup_warranty()` when the model asks for it. */
final class Warranty
{
    public function lookup_warranty(string $product): string
    {
        return "$product: two year limited warranty.";
    }
}

Ctxflow::init();

// The two ctxflow lines for the library: a config whose client is traced, and the tool wrapped.
$chat = new OpenAIChat(LlphantInstrumentation::openAiConfig(model: 'gpt-4o-mini'));
$param = new Parameter('product', 'string', 'The name of the product.');
$chat->addTool(LlphantInstrumentation::tool(new FunctionInfo('lookup_warranty', new Warranty(), 'Gives the warranty terms of a product.', [$param], [$param])));

foreach (['How long is the warranty on the Aurora kettle?', 'And on the Aurora toaster?'] as $turn => $question) {
    // agentTurn() is one agent turn: LLPhant has no agent of its own, and the core makes the turn from this span.
    conversation(fn() => agentTurn(function () use ($chat, $question): void {
        echo $chat->generateText($question), "\n";
    }, 'support-bot'), 'conv-llphant-1', userId: 'u1', turn: $turn);
}
// No shutdown call: the spans are flushed when the script ends.
