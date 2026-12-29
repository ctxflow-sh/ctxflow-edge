<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Illuminate\Contracts\Foundation\Application;
use Prism\Prism\PrismManager;
use Throwable;

/**
 * Instrumentation of Prism (`prism-php/prism`) for ctxflow for Laravel/Prism.
 *
 * Hook mechanism: Prism has no events or middleware for its calls, and its HTTP calls are in the format
 * of each provider. What it does have is one seam that every provider goes through: the `PrismManager`
 * of the container, which makes the `Provider` of each request, and a `Provider` that takes and returns
 * Prism's own request and response objects. So ctxflow decorates the manager (`Application::extend()`),
 * and the providers it makes (`TracedProvider`) read model, messages, usage and errors from Prism's
 * objects: one mapping for OpenAI, Anthropic, Gemini and the rest, no HTTP bodies, no patching, no PHP
 * extension. The cost is that the decorator extends Prism's `Provider` class, so it is tied to the
 * minor versions it was tested with: `composer.json` requires `prism-php/prism` `^0.103 || ^0.104`.
 *
 * Laravel finds `CtxflowPrismServiceProvider` by package discovery and calls `install()`; an app that
 * turned discovery off for `ctxflow/otel-prism` calls `PrismInstrumentation::install($app)` from its own provider.
 */
final class PrismInstrumentation
{
    /**
     * Make every provider that Prism resolves in `$app` a traced one. On a failure it warns once and
     * returns false, so the app goes on untraced.
     */
    public static function install(Application $app): bool
    {
        try {
            $app->extend(PrismManager::class, static fn(PrismManager $manager, Application $app): PrismManager => new TracedPrismManager($manager, $app));

            return true;
        } catch (Throwable $e) {
            Guard::warnOnce('install', 'is off, Prism is not traced: ' . $e->getMessage());

            return false;
        }
    }
}
