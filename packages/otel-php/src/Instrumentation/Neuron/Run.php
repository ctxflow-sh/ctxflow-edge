<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Neuron;

use NeuronAI\Agent\Agent;
use NeuronAI\Agent\AgentState;
use Throwable;

/**
 * What the listener knows of one run of an agent: its open spans (innermost last), the model call and
 * the tool calls in flight, the latest state of the run and the exception that failed it.
 *
 * @internal
 */
final class Run
{
    public function __construct(
        public readonly Agent $agent,
        public readonly string $key,
        public readonly string $workflowId,
    ) {}

    /** Span id of the `agentTurn()` span this run stands in for (it has no root span of its own). */
    public ?string $turnSpanId = null;

    public ?AgentState $state = null;

    /** The `invoke_agent` span of the run; null when `agentTurn()` made it. */
    public ?OpenSpan $root = null;

    /** @var list<OpenSpan> the current spans, innermost last */
    public array $open = [];

    public ?OpenSpan $chat = null;

    /** @var list<OpenSpan> the tool spans in flight (current ones are also in `$open`) */
    public array $tools = [];

    public ?Throwable $error = null;
}
