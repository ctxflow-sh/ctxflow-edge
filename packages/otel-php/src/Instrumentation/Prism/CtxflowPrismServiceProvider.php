<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Illuminate\Support\ServiceProvider;

/**
 * Laravel service provider of ctxflow for Laravel/Prism, found by package discovery (`extra.laravel`
 * of `ctxflow/otel`). Only Laravel loads this class, so `ctxflow/otel` needs no `illuminate/support`;
 * without Prism in the app it does nothing.
 */
final class CtxflowPrismServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        PrismInstrumentation::install($this->app);
    }
}
