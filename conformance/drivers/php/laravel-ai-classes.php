<?php

declare(strict_types=1);

use Illuminate\Contracts\JsonSchema\JsonSchema;
use Laravel\Ai\Contracts\Agent;
use Laravel\Ai\Contracts\HasTools;
use Laravel\Ai\Contracts\Tool;
use Laravel\Ai\Promptable;
use Laravel\Ai\Tools\Request;

/** The agent of a `laravel_ai_agent` step: its name, instructions and tools are those of the scenario. */
final class ConformanceLaravelAgent implements Agent, HasTools
{
    use Promptable;

    /** @param list<Tool> $tools */
    public function __construct(private readonly string $agentName, private readonly string $system, private readonly array $tools) {}

    public function name(): string
    {
        return $this->agentName;
    }

    public function instructions(): string
    {
        return $this->system;
    }

    /** @return list<Tool> */
    public function tools(): array
    {
        return $this->tools;
    }
}

/** The tool of a `laravel_ai_agent` step: one string argument (`topic`), the canned result of the scenario (or a throw). */
final class ConformanceLaravelTool implements Tool
{
    public function __construct(private readonly string $toolName, private readonly string $text, private readonly string $result, private readonly bool $fails) {}

    public function name(): string
    {
        return $this->toolName;
    }

    public function description(): string
    {
        return $this->text;
    }

    /** @return array<string, Illuminate\JsonSchema\Types\Type> */
    public function schema(JsonSchema $schema): array
    {
        return ['topic' => $schema->string()->description('What to look up.')->required()];
    }

    public function handle(Request $request): string
    {
        return $this->fails ? throw new RuntimeException('the tool failed') : $this->result;
    }
}
