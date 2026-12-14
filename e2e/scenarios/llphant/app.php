<?php

declare(strict_types=1);

/** A LLPhant chat with one tool the model calls: one agent turn, one tool round trip. */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\LLPhant\LlphantInstrumentation;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use LLPhant\Chat\FunctionInfo\Parameter;
use LLPhant\Chat\OpenAIChat;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

/** The tool of the app: LLPhant calls `lookup_policy()` when the model asks for it. */
final class Policies
{
    public function lookup_policy(string $query): string
    {
        return 'The Aurora kettle has a two year limited warranty. ' . $query;
    }
}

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

// A config whose client is traced (it reads OPENAI_API_KEY and OPENAI_BASE_URL), and the tool wrapped.
$chat = new OpenAIChat(LlphantInstrumentation::openAiConfig(model: 'gpt-4o-mini'));
$param = new Parameter('query', 'string', 'The question about a product.');
$chat->addTool(LlphantInstrumentation::tool(new FunctionInfo('lookup_policy', new Policies(), 'Looks up a product policy.', [$param], [$param])));

conversation(fn() => agentTurn(function () use ($chat): void {
    echo $chat->generateText('How long is the warranty on the Aurora kettle?'), "\n";
}, 'support-bot'), requiredEnv('CTXFLOW_E2E_CONVERSATION'), endUserId: requiredEnv('CTXFLOW_E2E_USER'));
// No shutdown call: the spans are flushed when the script ends.
