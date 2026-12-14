<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Neuron;

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\OpenAI\GenAi;
use NeuronAI\Agent\Agent;
use NeuronAI\Agent\AgentState;
use NeuronAI\Agent\Observability\InferenceStart;
use NeuronAI\Agent\Observability\InferenceStop;
use NeuronAI\Agent\Observability\ToolCalled;
use NeuronAI\Agent\Observability\ToolCalling;
use NeuronAI\Chat\Messages\Message;
use NeuronAI\Exceptions\HttpException;
use NeuronAI\Exceptions\ToolException;
use NeuronAI\Observability\ObservabilityEvent;
use NeuronAI\Workflow\ExecutionContext;
use NeuronAI\Workflow\Observability\NodeOutcome;
use NeuronAI\Workflow\Observability\WorkflowEnd;
use NeuronAI\Workflow\Observability\WorkflowError;
use NeuronAI\Workflow\Observability\WorkflowNodeEnd;
use NeuronAI\Workflow\Observability\WorkflowNodeStart;
use NeuronAI\Workflow\Observability\WorkflowStart;
use NeuronAI\Workflow\WorkflowStatus;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\SDK\Trace\ReadableSpanInterface;
use Throwable;
use UnexpectedValueException;

/**
 * Turns the observability events of one Neuron agent into spans. One run of the agent (`WorkflowStart`
 * to `WorkflowEnd`) is an `invoke_agent` span; each model call (`InferenceStart`/`InferenceStop`) is a
 * `chat` span and each tool call (`ToolCalling`/`ToolCalled`) an `execute_tool` span, all current while
 * they are open so that they nest. State is kept per run (the id of the run is stamped on every event),
 * and the listener never throws: a failure is logged once and the run goes on without spans.
 *
 * @internal
 */
final class AgentListener
{
    use LogsMessagesTrait;

    public const SCOPE_NAME = 'ctxflow.instrumentation.neuron-ai';

    /** @var array<string, Run> */
    private array $runs = [];

    /** @var array<string, true> */
    private static array $warned = [];

    /** @var array<string, self> by `workflowId:runId:attempt`: the listener that makes the spans of a run (the first one that sees it), until the run ends */
    private static array $owners = [];

    /** @var array<string, true> span ids of the `agentTurn()` spans that a run stands in for (one run each) */
    private static array $claimed = [];

    public function __construct(private readonly Agent $agent, private readonly string $agentName) {}

    public function __invoke(object $event): void
    {
        try {
            if ($event instanceof ObservabilityEvent) {
                $this->handle($event);
            }
        } catch (Throwable $e) {
            $this->warnOnce('failed', 'failed, the agent goes on without spans: ' . $e->getMessage());
            $this->abandon($event);
        }
    }

    /** After a failure of the listener: end every span of the run, so that no scope stays attached. */
    private function abandon(object $event): void
    {
        try {
            $execution = $event instanceof ObservabilityEvent ? $event->execution : null;
            $run = $execution === null ? null : ($this->runs[self::keyOf($execution)] ?? null);
            if ($run !== null) {
                $this->finish($run, null);
            }
        } catch (Throwable) {
            // nothing more can be done
        }
    }

    private static function keyOf(ExecutionContext $execution): string
    {
        return $execution->workflowId . ':' . $execution->runId . ':' . $execution->executionAttempt;
    }

    /** The run is over (or can no longer be followed): end its spans, forget it and release what it held. */
    private function finish(Run $run, ?Throwable $error): void
    {
        unset($this->runs[$run->key], self::$owners[$run->key]);
        if ($run->turnSpanId !== null) {
            unset(self::$claimed[$run->turnSpanId]);
        }
        $this->closeAll($run, keepRoot: false, error: $error);
    }

    private function handle(ObservabilityEvent $event): void
    {
        $execution = $event->execution;
        if ($execution === null || $event->branchId !== null) { // events of a parallel branch are not traced
            return;
        }
        // The same agent instrumented twice (or a copy of it) has two listeners: the first one to see a run owns it.
        $key = self::keyOf($execution);
        if (!isset(self::$owners[$key]) && $event instanceof WorkflowStart) {
            self::$owners[$key] = $this;
        }
        if ((self::$owners[$key] ?? null) !== $this) {
            return;
        }
        if ($event instanceof WorkflowStart) {
            // One run at a time for a workflow: an earlier one of it that is still here lost its end.
            foreach ($this->runs as $stale) {
                if ($stale->workflowId === $execution->workflowId) {
                    $this->finish($stale, null);
                }
            }
            $this->runs[$key] = $this->startRun($event->source instanceof Agent ? $event->source : $this->agent, $key, $execution->workflowId);

            return;
        }
        $run = $this->runs[$key] ?? null;
        if ($run === null) {
            return;
        }
        match (true) {
            $event instanceof WorkflowNodeStart => $this->rememberState($run, $event),
            $event instanceof InferenceStart => $this->startChat($run, $event),
            $event instanceof InferenceStop => $this->finishChat($run, $event),
            $event instanceof ToolCalling => $this->startTool($run, $event),
            $event instanceof ToolCalled => $this->finishTool($run, $event),
            $event instanceof WorkflowNodeEnd => $this->endNode($run, $event),
            $event instanceof WorkflowError => $this->noteError($run, $event),
            $event instanceof WorkflowEnd => $this->endRun($run, $event),
            default => null,
        };
    }

    /** `$agent` is the agent that runs: a copy made by `for()` is not the one that was instrumented. */
    private function startRun(Agent $agent, string $key, string $workflowId): Run
    {
        $run = new Run($agent, $key, $workflowId);
        $current = Span::getCurrent();
        // Inside `agentTurn()` the turn already has its `invoke_agent` span (made by the ctxflow tracer): the first run under it
        // stands in for the agent of the turn and makes no second one. A run inside that run (an agent called from a middleware or
        // a node) is another agent and makes its own span.
        $turnId = $current->getContext()->getSpanId();
        if (
            $current instanceof ReadableSpanInterface
            && $current->getInstrumentationScope()->getName() === Ctxflow::DISTRO_NAME
            && $current->getAttribute('gen_ai.operation.name') === 'invoke_agent'
            && !isset(self::$claimed[$turnId])
        ) {
            self::$claimed[$turnId] = true;
            $run->turnSpanId = $turnId;

            return $run;
        }
        $provider = $agent->getProvider();
        $run->root = $this->open($run, "invoke_agent {$this->agentName}", SpanKind::KIND_INTERNAL, [
            'gen_ai.operation.name' => 'invoke_agent',
            'gen_ai.agent.name' => $this->agentName,
            'gen_ai.provider.name' => NeuronGenAi::providerName($provider),
            'gen_ai.request.model' => $provider->getModel(),
        ]);

        return $run;
    }

    /** The state of the run changes between nodes; the model call reads its request (instructions and new messages). */
    private function rememberState(Run $run, WorkflowNodeStart $event): void
    {
        if ($event->state instanceof AgentState) {
            $run->state = $event->state;
        }
    }

    private function startChat(Run $run, InferenceStart $event): void
    {
        $provider = $run->agent->getProvider();
        $request = $run->state !== null && isset($run->state->request) ? $run->state->request : null;
        $instructions = $request?->instructions->getContent();
        $input = array_values([...$this->history($run->agent), ...($request->messages ?? [])]);
        if ($input !== []) { // the last message as the model got it (Neuron 4.1 adds the context of the turn to the question)
            $input = [...array_slice($input, 0, -1), $event->message];
        }
        $model = $provider->getModel();
        $run->chat = $this->open($run, "chat $model", SpanKind::KIND_CLIENT, NeuronGenAi::requestAttributes(NeuronGenAi::providerName($provider), $model, $input, $instructions));
    }

    private function finishChat(Run $run, InferenceStop $event): void
    {
        $chat = $run->chat;
        if ($chat === null) {
            return;
        }
        $chat->span->setAttributes(NeuronGenAi::responseAttributes($event->response->message(), $event->response->body()));
        $run->chat = null;
        $this->close($run, $chat);
    }

    private function startTool(Run $run, ToolCalling $event): void
    {
        $call = $event->tool;
        // The calls of a parallel batch overlap (all start, then all end): they are not current, each ends on its own.
        $run->tools[] = $this->open($run, 'execute_tool ' . $call->getName(), SpanKind::KIND_INTERNAL, NeuronGenAi::toolAttributes($call), current: !$event->fork, toolId: $call->getCallId(), toolName: $call->getName());
    }

    private function finishTool(Run $run, ToolCalled $event): void
    {
        $call = $event->tool;
        $found = null;
        foreach ($run->tools as $tool) { // by call id; a call with no id pairs with the oldest open call of its name
            if ($call->getCallId() !== null ? $tool->toolId === $call->getCallId() : ($tool->toolId === null && $tool->toolName === $call->getName())) {
                $found = $tool;
                break;
            }
        }
        if ($found === null) { // the call began in an earlier run (a deferred tool), or was rejected before it ran
            return;
        }
        $tool = $found;
        $run->tools = array_values(array_filter($run->tools, static fn(OpenSpan $t): bool => $t !== $tool));
        $result = NeuronGenAi::toolResult($call);
        if ($result !== null) {
            $tool->span->setAttribute('gen_ai.tool.call.result', $result);
        }
        if ($result === null || NeuronGenAi::toolFailed($call)) {
            $tool->span->setAttribute('error.type', 'tool_error');
            $tool->span->setStatus(StatusCode::STATUS_ERROR, $result ?? 'the tool threw');
        }
        if ($result === null && $tool->scope !== null) {
            // The tool threw (Neuron sends ToolCalled from a `finally`): the run fails next. Keep the span open, so
            // that the end of the run gives it the class of the exception as `error.type`.
            return;
        }
        $tool->scope === null ? $this->end($tool) : $this->close($run, $tool);
    }

    /** A node that suspended the run (an approval, a deferred tool) leaves no call open: close what it began. */
    private function endNode(Run $run, WorkflowNodeEnd $event): void
    {
        if ($event->outcome === NodeOutcome::Suspended) {
            $this->closeAll($run, keepRoot: true, error: null);
        }
    }

    private function endRun(Run $run, WorkflowEnd $event): void
    {
        $this->finish($run, $event->state->getStatus() === WorkflowStatus::Failed ? ($run->error ?? new \RuntimeException('the agent run failed')) : null);
    }

    /**
     * Another listener of the app may throw on `WorkflowEnd`, which Neuron reports as a `WorkflowError` and which keeps
     * the end from the listeners after it. So a `WorkflowError` for a run whose state is no longer running ends the run.
     */
    private function noteError(Run $run, WorkflowError $event): void
    {
        $run->error = $event->exception;
        $status = $run->state?->getStatus();
        if ($status !== null && $status !== WorkflowStatus::Running) {
            $this->finish($run, $status === WorkflowStatus::Failed ? $event->exception : null);
        }
    }

    /**
     * Close the open spans of the run, the innermost first. With an `$error` each gets the ERROR status
     * and `error.type` (the provider error code for the model call, the exception class for the run).
     * The exception is not recorded as a span event: its trace and message carry the URL of the call.
     */
    private function closeAll(Run $run, bool $keepRoot, ?Throwable $error): void
    {
        $run->chat = null;
        $detached = array_values(array_filter($run->tools, static fn(OpenSpan $t): bool => $t->scope === null));
        $run->tools = [];
        if ($error !== null) { // calls of a parallel batch still open: only the one the failure names is marked
            $failed = $this->failedTool($error, $detached);
            if ($failed !== null) {
                $this->fail($failed->span, $this->toolFailureClass($error) ?? $this->errorType($error), $error);
            }
        }
        foreach ($detached as $item) {
            $this->end($item);
        }
        while (($item = end($run->open)) !== false) {
            if ($keepRoot && $item === $run->root) {
                return;
            }
            if ($error !== null) {
                $this->fail($item->span, $item === $run->root ? $error::class : $this->errorType($error), $error);
            }
            $this->close($run, $item);
        }
    }

    /**
     * A tool of a parallel batch that threw: Neuron fails the run before any `ToolCalled`, and only the message of the
     * exception ("Tool NAME failed with CLASS: ...") says which call it was, with no call id. The call is known only
     * when exactly one open call has that name; with several the call is not known and none is marked.
     *
     * @param list<OpenSpan> $open
     */
    private function failedTool(Throwable $error, array $open): ?OpenSpan
    {
        $name = $this->toolFailure($error)[0] ?? null;
        $named = $name === null ? [] : array_values(array_filter($open, static fn(OpenSpan $t): bool => $t->toolName === $name));

        return count($named) === 1 ? $named[0] : null;
    }

    private function toolFailureClass(Throwable $error): ?string
    {
        return $this->toolFailure($error)[1] ?? null;
    }

    /** @return array{string, string}|null the tool name and the exception class that Neuron reports for a tool that threw in a parallel child */
    private function toolFailure(Throwable $error): ?array
    {
        for ($cause = $error; $cause !== null; $cause = $cause->getPrevious()) {
            if ($cause instanceof ToolException && preg_match('/^Tool (.+?) failed with ([\w\\\\]+): /s', $cause->getMessage(), $m) === 1) {
                return [$m[1], $m[2]];
            }
        }

        return null;
    }

    private function fail(SpanInterface $span, string $type, Throwable $e): void
    {
        $span->setAttribute('error.type', $type);
        $span->setStatus(StatusCode::STATUS_ERROR, $this->errorMessage($e));
    }

    /** The provider error code of a refused call (else the HTTP status); the class of any other exception. */
    private function errorType(Throwable $e): string
    {
        $http = $this->httpException($e);
        if ($http?->response !== null) {
            return GenAi::errorCode($http->response->body) ?? (string) $http->response->statusCode;
        }

        return $e::class;
    }

    private function errorMessage(Throwable $e): string
    {
        $http = $this->httpException($e);

        return ($http?->response === null ? null : GenAi::errorMessage($http->response->body)) ?? $e->getMessage();
    }

    private function httpException(Throwable $e): ?HttpException
    {
        for ($cause = $e; $cause !== null; $cause = $cause->getPrevious()) {
            if ($cause instanceof HttpException) {
                return $cause;
            }
        }

        return null;
    }

    /**
     * The messages stored for the conversation; none when the agent has no thread or its store fails.
     *
     * @return list<Message>
     */
    private function history(Agent $agent): array
    {
        try {
            $messages = [];
            foreach ($agent->getChatHistory()->getMessages() as $message) {
                $messages[] = self::message($message);
            }

            return $messages;
        } catch (Throwable) {
            return [];
        }
    }

    /** Neuron 4.0 does not type the messages of a history (4.1 does), so the check is made on a `mixed`. */
    private static function message(mixed $value): Message
    {
        return $value instanceof Message ? $value : throw new UnexpectedValueException('not a Neuron message');
    }

    /**
     * @param non-empty-string $name
     * @param SpanKind::KIND_* $kind
     * @param array<non-empty-string, bool|int|string|list<string>> $attributes
     */
    private function open(Run $run, string $name, int $kind, array $attributes, bool $current = true, ?string $toolId = null, ?string $toolName = null): OpenSpan
    {
        $span = Globals::tracerProvider()->getTracer(self::SCOPE_NAME)->spanBuilder($name)->setSpanKind($kind)->setAttributes($attributes)->startSpan();
        $item = new OpenSpan($span, $current ? $span->activate() : null, $toolId, $toolName);
        if ($current) {
            $run->open[] = $item;
        }

        return $item;
    }

    /** Detach and end one current span; the spans opened after it, if any are left, are ended first. A span that is not open is left alone. */
    private function close(Run $run, OpenSpan $item): void
    {
        if (!in_array($item, $run->open, true)) {
            return;
        }
        while (($last = array_pop($run->open)) !== null) {
            $this->end($last);
            if ($last === $item) {
                return;
            }
        }
    }

    private function end(OpenSpan $item): void
    {
        try {
            $item->scope?->detach();
        } finally {
            $item->span->end();
        }
    }

    private function warnOnce(string $key, string $message): void
    {
        if (!isset(self::$warned[$key])) {
            self::$warned[$key] = true;
            self::logWarning('ctxflow neuron-ai instrumentation: ' . $message);
        }
    }
}
