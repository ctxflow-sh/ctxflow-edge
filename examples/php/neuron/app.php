<?php

declare(strict_types=1);

/**
 * A Neuron AI agent with a tool; ctxflow traces its runs. From the repository root:
 *   composer install --working-dir=examples/php
 *   php -S 127.0.0.1:8090 examples/php/neuron/stub.php &      # offline stub; skip it to call OpenAI
 *   OPENAI_BASE_URI=http://127.0.0.1:8090/v1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
 *     OTEL_SERVICE_NAME=php-neuron php examples/php/neuron/app.php
 * With a real key: set OPENAI_API_KEY and leave OPENAI_BASE_URI unset.
 */

require __DIR__ . '/../vendor/autoload.php';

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

final class WarrantyTool extends Tool
{
    protected string $name = 'lookup_warranty';

    protected ?string $description = 'Look up the warranty terms of a product.';

    /** @return list<ToolProperty> */
    protected function properties(): array
    {
        return [new ToolProperty(name: 'product', type: PropertyType::STRING, description: 'The product name.', required: true)];
    }

    public function __invoke(string $product): string
    {
        return "$product: two year limited warranty.";
    }
}

final class SupportAgent extends Agent
{
    protected function provider(): AIProviderInterface
    {
        $baseUri = getenv('OPENAI_BASE_URI');

        return new OpenAILike($baseUri === false || $baseUri === '' ? 'https://api.openai.com/v1' : $baseUri, getenv('OPENAI_API_KEY') ?: 'sk-stub', 'gpt-4o-mini');
    }

    protected function instructions(): string
    {
        return 'You answer questions about the Aurora kettle. Use the tool for facts.';
    }

    protected function tools(): array
    {
        return [new WarrantyTool()];
    }
}

Ctxflow::init();

// The only ctxflow line for the library: the agent makes its own invoke_agent span (no agentTurn() needed).
$agent = NeuronInstrumentation::instrument(SupportAgent::make()->setThreadId('conv-neuron-1'), 'support-bot');

foreach (['How long is the warranty on the Aurora kettle?', 'And is it the same for the Aurora toaster?'] as $turn => $question) {
    conversation(fn() => print(($agent->chat(new UserMessage($question))->getMessage()?->getContent() ?? '') . "\n"), 'conv-neuron-1', userId: 'u1', turn: $turn);
}
// No shutdown call: the spans are flushed when the script ends.
