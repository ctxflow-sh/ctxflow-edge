<?php

declare(strict_types=1);

/** A Neuron AI agent with one tool: one agent run, one tool round trip. */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\Neuron\NeuronInstrumentation;
use NeuronAI\Agent\Agent;
use NeuronAI\Chat\Messages\UserMessage;
use NeuronAI\Providers\AIProviderInterface;
use NeuronAI\Providers\OpenAILike;
use NeuronAI\Tools\PropertyType;
use NeuronAI\Tools\Tool;
use NeuronAI\Tools\ToolProperty;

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

final class PolicyTool extends Tool
{
    protected string $name = 'lookup_policy';

    protected ?string $description = 'Look up a policy of a product.';

    /** @return list<ToolProperty> */
    protected function properties(): array
    {
        return [new ToolProperty(name: 'query', type: PropertyType::STRING, description: 'The question about a product.', required: true)];
    }

    public function __invoke(string $query): string
    {
        return 'The Aurora kettle has a two year limited warranty. ' . $query;
    }
}

final class SupportAgent extends Agent
{
    protected function provider(): AIProviderInterface
    {
        return new OpenAILike(requiredEnv('OPENAI_BASE_URL'), requiredEnv('OPENAI_API_KEY'), 'gpt-4o-mini');
    }

    protected function instructions(): string
    {
        return 'You answer questions about the Aurora kettle. Use the tool for facts.';
    }

    protected function tools(): array
    {
        return [new PolicyTool()];
    }
}

Ctxflow::init();

// The agent makes its own invoke_agent span (no agentTurn() needed).
$agent = NeuronInstrumentation::instrument(SupportAgent::make()->setThreadId(requiredEnv('CTXFLOW_E2E_CONVERSATION')), 'support-bot');

conversation(
    fn() => print(($agent->chat(new UserMessage('How long is the warranty on the Aurora kettle?'))->getMessage()?->getContent() ?? '') . "\n"),
    requiredEnv('CTXFLOW_E2E_CONVERSATION'),
    endUserId: requiredEnv('CTXFLOW_E2E_USER'),
);
// No shutdown call: the spans are flushed when the script ends.
