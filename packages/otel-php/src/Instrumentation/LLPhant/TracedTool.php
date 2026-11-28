<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LLPhant;

use Ctxflow\Otel\Instrumentation\OpenAI\Json;
use BadMethodCallException;
use Ctxflow\Semconv\Semconv;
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

    public function __construct(private readonly mixed $instance, private readonly string $name, private readonly string $description) {}

    /**
     * @param array<mixed> $arguments the arguments of the model, by name
     */
    public function __call(string $method, array $arguments): mixed
    {
        $call = $this->guard(fn(): array => $this->start($arguments));
        try {
            $target = [$this->instance, $method];
            $result = is_callable($target) ? $target(...$arguments) : throw new BadMethodCallException("$this->name is not a method of the tool");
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
            ->spanBuilder("execute_tool $this->name")
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttribute(Semconv::GEN_AI_OPERATION, Semconv::OPERATION_EXECUTE_TOOL)
            ->setAttribute('gen_ai.tool.name', $this->name)
            ->setAttribute('gen_ai.tool.type', 'function')
            ->setAttribute('gen_ai.tool.call.arguments', Json::encode($arguments))
            ->startSpan();
        if ($this->description !== '') {
            $span->setAttribute('gen_ai.tool.description', $this->description);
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
