<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LaravelAi;

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\GenAi\Json;
use Ctxflow\Semconv\Semconv;
use Illuminate\Queue\Events\JobExceptionOccurred;
use Illuminate\Queue\Events\JobFailed;
use Illuminate\Queue\Events\JobProcessed;
use Illuminate\Queue\Jobs\SyncJob;
use Laravel\Ai\Events;
use Laravel\Ai\Responses\Data\ToolCall;
use Laravel\Ai\Tools\ToolNameResolver;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\Context;
use OpenTelemetry\SDK\Trace\ReadableSpanInterface;
use Throwable;

/**
 * Turns the events of laravel/ai into spans. An agent run is an `invoke_agent` span, current while it runs
 * (tool code and sub-agents nest under it); each step of its tool loop is a `chat` span and each tool run
 * an `execute_tool` span (current while the tool runs), both children of the turn. An embeddings request is
 * an `embeddings` span. The spans are paired by the ids of the events. Inside `Ctxflow::agentTurn()` the span
 * of the helper stands for the turn: it is borrowed, so nothing is written on it and it is not ended here.
 * The listener never throws: a failure is logged once and the app goes on.
 *
 * @internal
 */
final class AgentListener
{
    use LogsMessagesTrait;

    public const SCOPE_NAME = 'ctxflow.instrumentation.laravel-ai';

    /** @var array<string, OpenSpan> by `turn:<invocation>`, `chat:<invocation>:<step>`, `tool:<tool invocation>`, `embeddings:<invocation>`, in the order they started */
    private array $open = [];

    /** @var array<string, array<ToolCall>> by invocation: the tool calls of the last step that no tool run has taken */
    private array $calls = [];

    private bool $warned = false;

    public function handle(object $event): void
    {
        try {
            match (true) {
                $event instanceof Events\PromptingAgent => $this->startTurn($event), // and StreamingAgent
                $event instanceof Events\AgentPrompted => $this->endTurn($event), // and AgentStreamed
                $event instanceof Events\AgentFailed => $this->fail("turn:$event->invocationId", $event->exception),
                $event instanceof Events\StartingStep => $this->startStep($event),
                $event instanceof Events\StepCompleted => $this->endStep($event),
                $event instanceof Events\StepFailed => $this->failRequest("chat:$event->invocationId:$event->stepNumber", $event->exception),
                $event instanceof Events\InvokingTool => $this->startTool($event),
                $event instanceof Events\ToolInvoked => $this->endTool($event),
                $event instanceof Events\ToolFailed => $this->fail("tool:$event->toolInvocationId", $event->exception),
                $event instanceof Events\GeneratingEmbeddings => $this->startEmbeddings($event),
                $event instanceof Events\EmbeddingsGenerated => $this->endEmbeddings($event),
                $event instanceof Events\EmbeddingsFailed => $this->failRequest("embeddings:$event->invocationId", $event->exception),
                default => null,
            };
        } catch (Throwable $e) {
            $this->warn($e);
        }
    }

    /** End every span that is still open, without output (the app abandoned a stream). */
    public function closeAll(): void
    {
        foreach (array_reverse(array_keys($this->open)) as $key) {
            try {
                $this->close($key);
            } catch (Throwable $e) {
                $this->warn($e);
            }
        }
        $this->calls = [];
    }

    /**
     * A queue worker lives on after its job: end what the job left open. A job that runs inside the caller
     * (the sync queue) is left alone, as the run that dispatched it may still be going on.
     */
    public function endJob(JobProcessed|JobFailed|JobExceptionOccurred $event): void
    {
        if (!$event->job instanceof SyncJob) {
            $this->closeAll();
        }
    }

    private function startTurn(Events\PromptingAgent $event): void
    {
        $prompt = $event->prompt;
        $key = "turn:$event->invocationId";
        $attributes = [
            'gen_ai.provider.name' => LaravelAiGenAi::providerName($prompt->provider),
            'gen_ai.request.model' => $prompt->model,
        ];
        if (isset($this->open[$key])) { // a failover: the same run, now on another provider
            if (!$this->open[$key]->borrowed) {
                $this->open[$key]->span->setAttributes($attributes);
            }

            return;
        }
        $helper = $this->helperSpan();
        if ($helper !== null) {
            $this->open[$key] = new OpenSpan($helper, $event->invocationId, borrowed: true);

            return;
        }
        $name = LaravelAiGenAi::agentName($prompt->agent);
        $attributes += ['gen_ai.operation.name' => 'invoke_agent', 'gen_ai.agent.name' => $name];
        if ($prompt->prompt !== '') {
            $attributes['input.value'] = $prompt->prompt;
        }
        $this->open($key, $event->invocationId, "invoke_agent $name", SpanKind::KIND_INTERNAL, $attributes, current: true);
    }

    /**
     * The current span if it is the `invoke_agent` of `Ctxflow::agentTurn()` and no run stands on it: the
     * first run inside the helper is its turn, a run nested in that one gets a span of its own.
     */
    private function helperSpan(): ?SpanInterface
    {
        $current = Span::getCurrent();
        if (!$current instanceof ReadableSpanInterface
            || $current->getInstrumentationScope()->getName() !== Ctxflow::DISTRO_NAME
            || $current->getAttribute(Semconv::AGENT_OPERATION) !== Semconv::AGENT_OPERATION_INVOKE) {
            return null;
        }
        foreach ($this->open as $item) {
            if ($item->borrowed && $item->span === $current) {
                return null;
            }
        }

        return $current;
    }

    private function endTurn(Events\AgentPrompted $event): void
    {
        $turn = $this->open["turn:$event->invocationId"] ?? null;
        if ($turn !== null && !$turn->borrowed) {
            $response = $event->response;
            $turn->span->setAttribute('output.value', $response->text);
            if ($response->conversationId !== null) {
                $turn->span->setAttribute('gen_ai.conversation.id', $response->conversationId);
            }
            // A conversation() block of the app wins over the participant of laravel/ai.
            $marked = $turn->span instanceof ReadableSpanInterface && $turn->span->getAttribute(Semconv::END_USER_ID) !== null;
            $user = $marked ? null : LaravelAiGenAi::endUserId($response->conversationUser);
            if ($user !== null) {
                $turn->span->setAttribute(Semconv::END_USER_ID, $user);
            }
        }
        $this->finishTurn($event->invocationId);
    }

    /** Close the turn and whatever of it got no end event. */
    private function finishTurn(string $invocationId): void
    {
        foreach (array_reverse($this->open) as $key => $item) {
            if ($item->invocationId === $invocationId) {
                $this->close($key);
            }
        }
        unset($this->calls[$invocationId]);
    }

    private function startStep(Events\StartingStep $event): void
    {
        $attributes = LaravelAiGenAi::requestAttributes(
            LaravelAiGenAi::providerName($event->provider),
            $event->model,
            (string) $event->agent->instructions(),
            $event->messages,
        );
        $this->open("chat:$event->invocationId:$event->stepNumber", $event->invocationId, "chat $event->model", SpanKind::KIND_CLIENT, $attributes);
    }

    private function endStep(Events\StepCompleted $event): void
    {
        $this->calls[$event->invocationId] = $event->response->toolCalls;
        $key = "chat:$event->invocationId:$event->stepNumber";
        if (isset($this->open[$key])) {
            $this->open[$key]->span->setAttributes(LaravelAiGenAi::responseAttributes($event->response));
            $this->close($key);
        }
    }

    private function startTool(Events\InvokingTool $event): void
    {
        $name = ToolNameResolver::resolve($event->tool);
        $attributes = [
            'gen_ai.operation.name' => 'execute_tool',
            'gen_ai.tool.name' => $name,
            'gen_ai.tool.type' => 'function',
            'gen_ai.tool.call.arguments' => Json::object($event->arguments),
        ];
        $description = (string) $event->tool->description();
        if ($description !== '') {
            $attributes['gen_ai.tool.description'] = $description;
        }
        $callId = $this->takeCallId($event->invocationId, $name, $event->arguments);
        if ($callId !== null) {
            $attributes['gen_ai.tool.call.id'] = $callId;
        }
        $this->open("tool:$event->toolInvocationId", $event->invocationId, "execute_tool $name", SpanKind::KIND_INTERNAL, $attributes, current: true);
    }

    /**
     * The tool events carry no id of the model's call: it is the oldest untaken call of the last step with the
     * same name and arguments, else unknown.
     *
     * @param array<mixed> $arguments
     */
    private function takeCallId(string $invocationId, string $name, array $arguments): ?string
    {
        foreach ($this->calls[$invocationId] ?? [] as $i => $call) {
            if ($call->name === $name && $call->arguments === $arguments) {
                unset($this->calls[$invocationId][$i]);

                return LaravelAiGenAi::callId($call);
            }
        }

        return null;
    }

    private function endTool(Events\ToolInvoked $event): void
    {
        $key = "tool:$event->toolInvocationId";
        if (isset($this->open[$key])) {
            $this->open[$key]->span->setAttribute('gen_ai.tool.call.result', LaravelAiGenAi::text($event->result));
            $this->close($key);
        }
    }

    private function startEmbeddings(Events\GeneratingEmbeddings $event): void
    {
        $this->open("embeddings:$event->invocationId", $event->invocationId, "embeddings $event->model", SpanKind::KIND_CLIENT, [
            'gen_ai.operation.name' => 'embeddings',
            'gen_ai.provider.name' => LaravelAiGenAi::providerName($event->provider),
            'gen_ai.request.model' => $event->model,
        ]);
    }

    private function endEmbeddings(Events\EmbeddingsGenerated $event): void
    {
        $key = "embeddings:$event->invocationId";
        if (isset($this->open[$key])) {
            $this->open[$key]->span->setAttribute('gen_ai.usage.input_tokens', $event->response->usage->inputTokens);
            $this->close($key);
        }
    }

    /** A failed run or tool: the class of the exception and the exception itself. */
    private function fail(string $key, Throwable $e): void
    {
        $item = $this->open[$key] ?? null;
        if ($item === null) {
            return;
        }
        if (!$item->borrowed) {
            $item->span->setAttribute('error.type', $e::class);
            $item->span->recordException($e);
            $item->span->setStatus(StatusCode::STATUS_ERROR, $e->getMessage());
        }
        str_starts_with($key, 'turn:') ? $this->finishTurn($item->invocationId) : $this->close($key);
    }

    /** A failed request to the provider: its error code and message. An error that the provider answered is not recorded as an exception. */
    private function failRequest(string $key, Throwable $e): void
    {
        $item = $this->open[$key] ?? null;
        if ($item === null) {
            return;
        }
        [$type, $message, $answered] = LaravelAiGenAi::error($e);
        $item->span->setAttribute('error.type', $type);
        if (!$answered) {
            $item->span->recordException($e);
        }
        $item->span->setStatus(StatusCode::STATUS_ERROR, $message);
        $this->close($key);
    }

    /**
     * Start a span, a child of its turn (or of the current span); a current one is activated.
     *
     * @param non-empty-string $name
     * @param SpanKind::KIND_* $kind
     * @param array<non-empty-string, bool|int|string|list<string>> $attributes
     */
    private function open(string $key, string $invocationId, string $name, int $kind, array $attributes, bool $current = false): void
    {
        $this->close($key); // a stale one that lost its end
        $context = Context::getCurrent();
        $turn = $this->open["turn:$invocationId"] ?? null;
        $span = Globals::tracerProvider()->getTracer(self::SCOPE_NAME)
            ->spanBuilder($name)
            ->setSpanKind($kind)
            ->setParent($turn === null ? $context : $turn->span->storeInContext($context))
            ->setAttributes($attributes)
            ->startSpan();
        $this->open[$key] = new OpenSpan($span, $invocationId, $current ? $span->activate() : null);
    }

    /**
     * End an open span. Scopes are a stack: those activated after its own are detached first (their spans
     * stay open, no longer current), so two streams read in turns do not mix up the context.
     */
    private function close(string $key): void
    {
        $item = $this->open[$key] ?? null;
        if ($item === null) {
            return;
        }
        $position = (int) array_search($key, array_keys($this->open), true);
        unset($this->open[$key]);
        try {
            if ($item->scope !== null) {
                foreach (array_reverse(array_slice($this->open, $position)) as $later) {
                    $later->scope?->detach();
                    $later->scope = null;
                }
                $item->scope->detach();
            }
        } finally {
            if (!$item->borrowed) {
                $item->span->end();
            }
        }
    }

    private function warn(Throwable $e): void
    {
        if (!$this->warned) {
            $this->warned = true;
            self::logWarning('ctxflow laravel-ai instrumentation failed, the app goes on without a span: ' . $e->getMessage());
        }
    }
}
