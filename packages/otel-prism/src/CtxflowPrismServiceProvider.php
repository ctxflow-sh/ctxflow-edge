<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Illuminate\Support\ServiceProvider;

/**
 * Laravel service provider of ctxflow for Laravel/Prism, found by package discovery (`extra.laravel`
 * of `ctxflow/otel-prism`).
 */
final class CtxflowPrismServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        PrismInstrumentation::install($this->app);
    }
}
