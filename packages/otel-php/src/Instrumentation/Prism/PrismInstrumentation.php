<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Composer\InstalledVersions;
use Illuminate\Contracts\Foundation\Application;
use Prism\Prism\PrismManager;
use Throwable;

/**
 * Instrumentation of Prism (`prism-php/prism`, an optional package: it is in `suggest`, never in `require`).
 *
 * Hook mechanism: Prism has no events or middleware for its calls, and its HTTP calls are in the format
 * of each provider. What it does have is one seam that every provider goes through: the `PrismManager`
 * of the container, which makes the `Provider` of each request, and a `Provider` that takes and returns
 * Prism's own request and response objects. So ctxflow decorates the manager (`Application::extend()`),
 * and the providers it makes (`TracedProvider`) read model, messages, usage and errors from Prism's
 * objects: one mapping for OpenAI, Anthropic, Gemini and the rest, no HTTP bodies, no patching, no PHP
 * extension. The cost is that the decorator extends Prism's `Provider` class, so it is tied to the
 * minor version it was tested with (`SUPPORTED`): with another one it is not installed and one warning
 * is logged.
 *
 * Laravel finds `CtxflowPrismServiceProvider` by package discovery and calls `install()`; an app that
 * turned discovery off for `ctxflow/otel` calls `PrismInstrumentation::install($app)` from its own provider.
 */
final class PrismInstrumentation
{
    private const PACKAGE = 'prism-php/prism';

    /** Supported versions of Prism: `>= SUPPORTED[0]` and `< SUPPORTED[1]`. */
    private const SUPPORTED = ['0.103.0', '0.104.0'];

    /**
     * Make every provider that Prism resolves in `$app` a traced one. Returns false (and warns once)
     * when Prism is not usable, so the app goes on untraced.
     */
    public static function install(Application $app): bool
    {
        try {
            if (!class_exists(PrismManager::class)) {
                return false; // Prism is not installed: nothing to do, nothing to say
            }
            $version = InstalledVersions::getVersion(self::PACKAGE);
            if ($version === null || version_compare($version, self::SUPPORTED[0], '<') || version_compare($version, self::SUPPORTED[1], '>=')) {
                Guard::warnOnce('version', sprintf('prism-php/prism %s is not supported (supported: >= %s and < %s), Prism is not traced', InstalledVersions::getPrettyVersion(self::PACKAGE) ?? 'of unknown version', self::SUPPORTED[0], self::SUPPORTED[1]));

                return false;
            }
            $app->extend(PrismManager::class, static fn(PrismManager $manager, Application $app): PrismManager => new TracedPrismManager($manager, $app));

            return true;
        } catch (Throwable $e) {
            Guard::warnOnce('install', 'is off, Prism is not traced: ' . $e->getMessage());

            return false;
        }
    }
}
