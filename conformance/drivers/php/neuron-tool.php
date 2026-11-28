<?php

declare(strict_types=1);

use NeuronAI\Tools\PropertyType;
use NeuronAI\Tools\Tool;
use NeuronAI\Tools\ToolProperty;

/**
 * The tool of a `neuron_agent` step: a Neuron tool with one string argument (`topic`) that answers with
 * the canned text of the scenario. Loaded by run.php only for that step, so the driver runs without Neuron.
 */
final class ConformanceNeuronTool extends Tool
{
    public function __construct(string $name, string $description, private readonly string $answer)
    {
        $this->name = $name;
        $this->description = $description;
    }

    /** @return list<ToolProperty> */
    protected function properties(): array
    {
        return [new ToolProperty(name: 'topic', type: PropertyType::STRING, description: 'What to look up.', required: true)];
    }

    public function __invoke(string $topic): string
    {
        return $this->answer;
    }
}
