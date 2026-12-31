<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\LaravelAi;

use Illuminate\Support\ServiceProvider;

/**
 * Laravel service provider of ctxflow for the Laravel AI SDK, found by package discovery (`extra.laravel`
 * of `ctxflow/otel-laravel-ai`). It only listens to events: the app calls `Ctxflow::init()` itself.
 */
final class CtxflowLaravelAiServiceProvider extends ServiceProvider
{
    public function boot(): void
    {
        LaravelAiInstrumentation::install($this->app);
    }
}
