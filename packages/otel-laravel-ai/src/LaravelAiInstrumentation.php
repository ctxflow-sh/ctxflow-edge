<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LaravelAi;

use Illuminate\Contracts\Events\Dispatcher;
use Illuminate\Contracts\Foundation\Application;
use Illuminate\Queue\Events\JobExceptionOccurred;
use Illuminate\Queue\Events\JobFailed;
use Illuminate\Queue\Events\JobProcessed;
use Laravel\Ai\Events;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use RuntimeException;
use Throwable;

/**
 * Instrumentation of the Laravel AI SDK (`laravel/ai`) for ctxflow.
 *
 * Hook mechanism: laravel/ai dispatches public events at the start and the end of each agent run, model
 * call (a step of the tool loop), tool run and embeddings request. ctxflow listens to them and makes the
 * spans (`AgentListener`): no decorators, no patching, no PHP extension.
 *
 * Laravel finds `CtxflowLaravelAiServiceProvider` by package discovery and calls `install()`; an app that
 * turned discovery off for `ctxflow/otel-laravel-ai` calls `LaravelAiInstrumentation::install($app)` from
 * the `boot()` of its own provider.
 */
final class LaravelAiInstrumentation
{
    use LogsMessagesTrait;

    /** The events that the listener needs; an older laravel/ai lacks some of them. */
    private const EVENTS = [
        Events\PromptingAgent::class,
        Events\AgentPrompted::class,
        Events\AgentFailed::class,
        Events\StreamingAgent::class,
        Events\AgentStreamed::class,
        Events\StartingStep::class,
        Events\StepCompleted::class,
        Events\StepFailed::class,
        Events\InvokingTool::class,
        Events\ToolInvoked::class,
        Events\ToolFailed::class,
        Events\GeneratingEmbeddings::class,
        Events\EmbeddingsGenerated::class,
        Events\EmbeddingsFailed::class,
    ];

    /** Container key that marks an instrumented app. */
    private const INSTALLED = 'ctxflow.instrumentation.laravel-ai';

    private static bool $warned = false;

    /**
     * Trace the calls of laravel/ai in `$app`; a second call does nothing. If the installed laravel/ai lacks
     * the events (or anything else fails) a warning is logged once, false is returned and the app goes on
     * untraced.
     */
    public static function install(Application $app): bool
    {
        try {
            if ($app->bound(self::INSTALLED)) {
                return true;
            }
            $missing = array_values(array_filter(self::EVENTS, static fn(string $event): bool => !class_exists($event)));
            if ($missing !== []) {
                throw new RuntimeException('the installed laravel/ai has no ' . implode(', ', $missing));
            }
            $listener = new AgentListener();
            $events = $app->make(Dispatcher::class);
            foreach (self::EVENTS as $event) {
                $events->listen($event, $listener->handle(...));
            }
            // A stream that the app abandons sends no end event: close what is left open with the
            // request or the queue job.
            $app->terminating($listener->closeAll(...));
            foreach ([JobProcessed::class, JobFailed::class, JobExceptionOccurred::class] as $event) {
                $events->listen($event, $listener->endJob(...));
            }
            $app->instance(self::INSTALLED, true);

            return true;
        } catch (Throwable $e) {
            if (!self::$warned) {
                self::$warned = true;
                self::logWarning('ctxflow laravel-ai instrumentation is off, laravel/ai is not traced: ' . $e->getMessage());
            }

            return false;
        }
    }
}
