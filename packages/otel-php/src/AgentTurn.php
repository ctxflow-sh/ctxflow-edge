<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use OpenTelemetry\API\Trace\SpanInterface;

/**
 * The turn that `agentTurn()` hands to its block: sets the question and the answer of the turn on the
 * `invoke_agent` span, as plain text (`input.value` and `output.value`, OpenInference content keys). They are
 * content keys like any other; the SDK does not drop or mask them.
 */
final class AgentTurn
{
    private const INPUT_VALUE = 'input.value';
    private const OUTPUT_VALUE = 'output.value';

    /** @internal Made by `agentTurn()`. */
    public function __construct(private readonly SpanInterface $span) {}

    /** Set `input.value` on the turn span: the question of the turn. */
    public function setInput(string $text): void
    {
        $this->span->setAttribute(self::INPUT_VALUE, $text);
    }

    /** Set `output.value` on the turn span: the answer of the turn. */
    public function setOutput(string $text): void
    {
        $this->span->setAttribute(self::OUTPUT_VALUE, $text);
    }
}
