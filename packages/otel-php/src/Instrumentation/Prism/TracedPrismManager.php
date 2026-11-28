<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Closure;
use Illuminate\Contracts\Foundation\Application;
use Prism\Prism\Enums\Provider as ProviderEnum;
use Prism\Prism\PrismManager;
use Prism\Prism\Providers\Provider;

/**
 * The `PrismManager` of the container, decorated: every provider it resolves is a `TracedProvider`
 * (the provider of Prism's own config or one added with `extend()`).
 *
 * @internal
 */
final class TracedPrismManager extends PrismManager
{
    public function __construct(private readonly PrismManager $inner, Application $app)
    {
        parent::__construct($app);
    }

    /** @param array<string, mixed> $providerConfig */
    public function resolve(ProviderEnum|string $name, array $providerConfig = []): Provider
    {
        $provider = $this->inner->resolve($name, $providerConfig);

        return $provider instanceof TracedProvider ? $provider : new TracedProvider($provider);
    }

    public function extend(string $provider, Closure $callback): self
    {
        $this->inner->extend($provider, $callback);

        return $this;
    }
}
