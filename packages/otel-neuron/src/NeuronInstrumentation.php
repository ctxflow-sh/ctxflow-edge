<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Neuron;

use NeuronAI\Agent\Agent;
use NeuronAI\Observability\ObservabilityEvent;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use ReflectionClass;
use Throwable;

/**
 * Instrumentation of Neuron AI 4.x (`neuron-core/neuron-ai`, an optional package: it is in `suggest`,
 * never in `require`).
 *
 * Hook mechanism: Neuron emits typed observability events (PSR-14, one dispatcher per agent) and takes
 * listeners with `Agent::subscribe()`. ctxflow subscribes one listener to an agent and makes spans from
 * the events: it is plain PHP, needs no `ext-opentelemetry` and no patching, and it covers every
 * provider Neuron has (the model call is read from Neuron's own `Message` and `Usage`, not from the HTTP
 * bodies). An agent run is an `invoke_agent` span, each model call a `chat` span and each tool call an
 * `execute_tool` span. The app calls `instrument()` once for each agent it builds:
 *
 * ```php
 * $agent = NeuronInstrumentation::instrument(MyAgent::make()->setThreadId($threadId));
 * ```
 *
 * The run makes its own `invoke_agent` span, so `agentTurn()` is not needed around it; if the app does
 * wrap the run in `agentTurn()`, that span is the turn and no second one is made.
 */
final class NeuronInstrumentation
{
    use LogsMessagesTrait;

    private static bool $warned = false;

    /**
     * Trace `$agent`; returns it. `$name` is `gen_ai.agent.name` (default: the short class name of the
     * agent). If the hook cannot be set (an unsupported version of the library) a warning is logged and
     * the agent runs as it was. Calling it twice on an agent (or a copy) is safe: the first listener to see a run
     * makes its spans. The tool calls of a parallel batch get overlapping spans that are not current.
     *
     * @template T of object
     * @param T $agent
     * @return T
     */
    public static function instrument(object $agent, ?string $name = null): object
    {
        try {
            if (!$agent instanceof Agent) {
                throw new \InvalidArgumentException('not a NeuronAI\\Agent\\Agent (Neuron AI 4.x)');
            }
            $agent->subscribe(ObservabilityEvent::class, new AgentListener($agent, $name ?? self::nameOf($agent)));
        } catch (Throwable $e) {
            if (!self::$warned) { // once per process, not once per agent
                self::$warned = true;
                self::logWarning('ctxflow neuron-ai instrumentation is off, the agent is not traced: ' . $e->getMessage());
            }
        }

        return $agent;
    }

    private static function nameOf(Agent $agent): string
    {
        $reflection = new ReflectionClass($agent);

        return $reflection->isAnonymous() ? 'agent' : $reflection->getShortName();
    }
}
