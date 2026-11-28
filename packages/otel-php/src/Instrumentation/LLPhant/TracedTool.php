<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use Ctxflow\Otel\Instrumentation\OpenAI\Json;
use Ctxflow\Semconv\Semconv;
use LLPhant\Chat\FunctionInfo\FunctionInfo;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\ScopeInterface;
use Throwable;

/**
 * The instance of a traced LLPhant tool: calls the tool of the app and wraps the call in an
 * `execute_tool <name>` span. An exception of the tool is recorded and rethrown unchanged; a failure of the
 * instrumentation is logged once and the call goes on.
 *
 * @internal
 */
final class TracedTool
{
    use LogsMessagesTrait;

    private static bool $warned = false;

    /** @param FunctionInfo $tool the original tool: its own `callWithArguments()` does the call */
    public function __construct(private readonly FunctionInfo $tool) {}

    /** The tool instance of the app, without the span. Named so that it cannot be a method of an app tool. */
    public function ctxflowInstance(): mixed
    {
        return $this->tool->instance;
    }

    /**
     * @param array<string, mixed> $arguments the arguments of the model, by name
     */
    public function __call(string $method, array $arguments): mixed
    {
        $call = $this->guard(fn(): array => $this->start($arguments));
        try {
            // LLPhant's own call, made from its non-strict file: a string "3" for an `int` parameter is coerced
            // as it is without the span (this file is `strict_types`, a direct call from here would throw).
            $result = $this->tool->callWithArguments($arguments);
            if ($call !== null) {
                $this->guard(fn() => $call[0]->setAttribute('gen_ai.tool.call.result', is_string($result) ? $result : Json::encode($result)));
            }

            return $result;
        } catch (Throwable $e) {
            if ($call !== null) {
                $this->guard(fn() => $this->fail($call[0], $e));
            }
            throw $e;
        } finally {
            if ($call !== null) {
                $this->guard($call[1]->detach(...));
                $this->guard($call[0]->end(...));
            }
        }
    }

    /**
     * @param array<mixed> $arguments
     * @return array{SpanInterface, ScopeInterface}
     */
    private function start(array $arguments): array
    {
        $span = Globals::tracerProvider()->getTracer('ctxflow.instrumentation.llphant')
            ->spanBuilder("execute_tool {$this->tool->name}")
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttribute(Semconv::GEN_AI_OPERATION, Semconv::OPERATION_EXECUTE_TOOL)
            ->setAttribute('gen_ai.tool.name', $this->tool->name)
            ->setAttribute('gen_ai.tool.type', 'function')
            ->setAttribute('gen_ai.tool.call.arguments', $arguments === [] ? '{}' : Json::encode($arguments))
            ->startSpan();
        if ($this->tool->description !== '') {
            $span->setAttribute('gen_ai.tool.description', $this->tool->description);
        }

        return [$span, $span->activate()];
    }

    private function fail(SpanInterface $span, Throwable $e): void
    {
        $span->setAttribute('error.type', $e::class);
        $span->recordException($e);
        $span->setStatus(StatusCode::STATUS_ERROR, $e->getMessage());
    }

    /**
     * @template T
     * @param callable(): T $block
     * @return T|null
     */
    private function guard(callable $block): mixed
    {
        try {
            return $block();
        } catch (Throwable $e) {
            if (!self::$warned) {
                self::$warned = true;
                self::logWarning('ctxflow llphant instrumentation failed, the tool call goes on without a span: ' . $e->getMessage());
            }

            return null;
        }
    }
}
