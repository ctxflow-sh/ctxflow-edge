<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Ctxflow\Otel\GenAi\Json;
use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Common\Time\Clock;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use Prism\Prism\Structured\Step as StructuredStep;
use Prism\Prism\Text\Step as TextStep;
use Prism\Prism\Tool;
use Prism\Prism\ValueObjects\ToolError;
use Prism\Prism\ValueObjects\ToolOutput;
use Throwable;

/**
 * Collects the `execute_tool <name>` spans of the tools of one Prism call. A span starts when the tool
 * starts (so the tool's own spans nest under it, a child of the current span like the `chat` spans) and
 * keeps its real end time; it is ended after the call, when `settle()` can give it the id of the matching
 * tool call of the model (Prism gives the id to the tool code in no way). Spans that match no tool call
 * are ended without an id.
 *
 * @internal
 */
final class ToolRecorder
{
    /** @var list<ToolRun> */
    private array $runs = [];

    /**
     * The tools of a request, wrapped. A concurrent tool runs in another process, where no span of this one
     * can be used: it is left as it is, with no span.
     *
     * @param array<int, Tool> $tools
     * @return array<int, Tool>
     */
    public function wrap(array $tools): array
    {
        return array_values(array_map(fn(Tool $tool): Tool => $tool->isConcurrent() ? $tool : new TracedTool($tool, $this), $tools));
    }

    /** @param array<int|string, mixed> $arguments */
    public function start(Tool $tool, array $arguments): ToolRun
    {
        $start = Clock::getDefault()->now();
        $span = Globals::tracerProvider()->getTracer(TracedProvider::SCOPE_NAME)
            ->spanBuilder('execute_tool ' . $tool->name())
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setStartTimestamp($start)
            ->setAttribute(Semconv::GEN_AI_OPERATION, Semconv::OPERATION_EXECUTE_TOOL)
            ->setAttribute('gen_ai.tool.name', $tool->name())
            ->setAttribute('gen_ai.tool.type', 'function')
            ->setAttribute('gen_ai.tool.call.arguments', Json::encode($arguments === [] ? new \stdClass() : $arguments))
            ->startSpan();
        if ($tool->description() !== '') {
            $span->setAttribute('gen_ai.tool.description', $tool->description());
        }

        return $this->runs[] = new ToolRun($tool->name(), self::key($arguments), $start, $span, $span->activate());
    }

    /** The tool returned: a `ToolError` is a failure that Prism handled and gave to the model as the result. */
    public function finish(ToolRun $run, string|ToolOutput|ToolError $output): void
    {
        $this->close($run);
        if ($output instanceof ToolError) {
            $run->span->setAttribute('gen_ai.tool.call.result', $output->message);
            $run->span->setAttribute('error.type', 'tool_error');
            $run->span->setStatus(StatusCode::STATUS_ERROR, $output->message);

            return;
        }
        $run->span->setAttribute('gen_ai.tool.call.result', is_string($output) ? $output : $output->result);
    }

    public function fail(ToolRun $run, Throwable $e): void
    {
        $this->close($run);
        $run->span->setAttribute('error.type', $e::class);
        $run->span->recordException($e);
        $run->span->setStatus(StatusCode::STATUS_ERROR, $e->getMessage());
    }

    /**
     * Give the id of the tool call of the model to the run of each tool call (same name and arguments, in
     * order), then end every span. Returns, for each step with tool calls that ran, the start of its first
     * tool and the end of its last.
     *
     * @param list<TextStep|StructuredStep> $steps
     * @return array<int, array{int, int}> by step index
     */
    public function settle(array $steps): array
    {
        $bounds = [];
        foreach ($steps as $i => $step) {
            foreach ($step->toolCalls as $call) {
                $run = $this->take($call->name, self::key($call->arguments()));
                if ($run === null) {
                    continue;
                }
                $run->callId = $call->resultId ?? $call->id;
                $end = $run->end ?? $run->start;
                $bounds[$i] = [min($bounds[$i][0] ?? $run->start, $run->start), max($bounds[$i][1] ?? $end, $end)];
            }
        }
        foreach ($this->runs as $run) {
            if ($run->callId !== null) {
                $run->span->setAttribute('gen_ai.tool.call.id', $run->callId);
            }
            $run->span->end($run->end);
        }
        $this->runs = [];

        return $bounds;
    }

    private function close(ToolRun $run): void
    {
        $run->end = Clock::getDefault()->now();
        $run->scope->detach();
    }

    private function take(string $name, string $key): ?ToolRun
    {
        foreach ($this->runs as $run) {
            if ($run->callId === null && $run->name === $name && $run->argumentsKey === $key) {
                $run->callId = '';

                return $run;
            }
        }

        return null;
    }

    /** @param array<int|string, mixed> $arguments */
    private static function key(array $arguments): string
    {
        return Json::encode($arguments);
    }
}
