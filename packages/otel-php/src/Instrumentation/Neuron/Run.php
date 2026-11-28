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
    public function __construct(public readonly Agent $agent) {}

    public ?AgentState $state = null;

    /** The `invoke_agent` span of the run; null when `agentTurn()` made it. */
    public ?OpenSpan $root = null;

    /** @var list<OpenSpan> */
    public array $open = [];

    public ?OpenSpan $chat = null;

    /** @var array<string, OpenSpan> by call id (else tool name) */
    public array $tools = [];

    public ?Throwable $error = null;
}
