<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Composer\InstalledVersions;
use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Instrumentation\Configurator;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\NoopTracerProvider;
use OpenTelemetry\Context\Context;
use OpenTelemetry\API\Instrumentation\ContextKeys;
use OpenTelemetry\Contrib\Otlp\SpanExporterFactory;
use OpenTelemetry\SDK\Common\Attribute\Attributes;
use OpenTelemetry\SDK\Common\Configuration\Configuration;
use OpenTelemetry\SDK\Common\Util\ComposerHandler;
use OpenTelemetry\SDK\Common\Util\ShutdownHandler;
use OpenTelemetry\SDK\Registry;
use OpenTelemetry\SDK\Resource\Detectors;
use OpenTelemetry\SDK\Resource\ResourceInfo;
use OpenTelemetry\SDK\Sdk;
use OpenTelemetry\SDK\SdkAutoloader;
use OpenTelemetry\SDK\Propagation\PropagatorFactory;
use OpenTelemetry\SDK\Trace\ExporterFactory;
use OpenTelemetry\SDK\Trace\SamplerFactory;
use OpenTelemetry\SDK\Trace\SpanProcessorFactory;
use OpenTelemetry\SDK\Trace\TracerProviderInterface;
use OpenTelemetry\SDK\Trace\TracerProviderBuilder;
use Psr\SimpleCache\CacheInterface;
use RuntimeException;
use Throwable;

/** Entry points of the SDK: `init()` for code, `bootstrap()` for zero-code (`OTEL_PHP_AUTOLOAD_ENABLED=true`). */
final class Ctxflow
{
    use LogsMessagesTrait;

    public const DISTRO_NAME = 'ctxflow/otel';

    private static ?TracerProviderInterface $installed = null;

    /**
     * Install the ctxflow pipeline as the global SDK (idempotent) and return the tracer provider.
     * Spans are batched and flushed when the process ends.
     *
     * @throws RuntimeException when `OTEL_SDK_DISABLED` or `OTEL_CONFIG_FILE` is set
     */
    public static function init(): TracerProviderInterface
    {
        if (SdkAutoloader::isEnabled()) {
            Globals::tracerProvider(); // zero-code mode: the initializer of `bootstrap()` installs it
        }
        if (self::$installed !== null) {
            return self::$installed;
        }
        if (self::hasForeignProvider()) {
            throw new RuntimeException('init() found a global tracer provider that is not the ctxflow one: one the app installed, or the plain OpenTelemetry autoloader provider when the zero-code start failed (see its warning in the log). ctxflow cannot add processors to it. Call init() before the app installs its own provider, or use the zero-code start');
        }
        $provider = self::build();
        Sdk::builder()->setTracerProvider($provider)
            ->setPropagator((new PropagatorFactory())->create())
            ->buildAndRegisterGlobal();

        return $provider;
    }

    /**
     * The PSR-16 cache where `prompt()` keeps the downloaded prompts, for the blocks that pass none; null removes it.
     * Without one each process keeps its own copy, which in PHP-FPM lasts one request.
     */
    public static function setPromptCache(?CacheInterface $cache): void
    {
        PromptCache::$default = $cache;
    }

    /**
     * Zero-code: replaces the initializer of `SdkAutoloader` with the ctxflow pipeline. It never
     * throws: a failure (a provider the app installed) is logged once and
     * ctxflow installs nothing, so the app keeps running.
     */
    public static function bootstrap(): void
    {
        try {
            if (!SdkAutoloader::isEnabled() || Sdk::isDisabled() || Configuration::has('OTEL_CONFIG_FILE') || self::isExcluded()) {
                return; // nothing to install: the OpenTelemetry autoloader does what it does
            }
            Config::fromEnv();
            if (self::hasForeignProvider(false)) {
                throw new RuntimeException('a tracer provider that the app installed is already global');
            }
            Globals::reset(); // @internal, but it is how an initializer is replaced
            Globals::registerInitializer(static fn(Configurator $c): Configurator => $c
                ->withTracerProvider(self::build())
                ->withPropagator((new PropagatorFactory())->create()));
        } catch (Throwable $e) {
            self::logWarning('ctxflow is not installed: ' . $e->getMessage());
        }
    }

    /** The same skips as `SdkAutoloader::autoload()`: a Composer script, an excluded URL or request header. */
    private static function isExcluded(): bool
    {
        return (class_exists(ComposerHandler::class) && ComposerHandler::isRunning())
            || SdkAutoloader::isExcludedUrl()
            || self::callIfPresent(SdkAutoloader::class, 'isExcludedRequestHeader');
    }

    /** Call a static predicate that the oldest supported SDKs do not have (false when it is missing). */
    private static function callIfPresent(string $class, string $method): bool
    {
        return is_callable([$class, $method]) && $class::$method() === true;
    }

    /** Whether the global tracer provider is a real one that ctxflow did not install. */
    private static function hasForeignProvider(bool $force = true): bool
    {
        $context = Context::getCurrent()->get(ContextKeys::tracerProvider());
        if ($context !== null) {
            return !$context instanceof NoopTracerProvider;
        }

        return $force && !Globals::tracerProvider() instanceof NoopTracerProvider;
    }

    private static function build(): TracerProviderInterface
    {
        if (Sdk::isDisabled() || Configuration::has('OTEL_CONFIG_FILE')) {
            throw new RuntimeException('ctxflow needs the OpenTelemetry SDK enabled: unset OTEL_SDK_DISABLED and OTEL_CONFIG_FILE');
        }
        Config::fromEnv();
        foreach (Config::OTEL_ENV_DEFAULTS as $name => $value) {
            if (!Configuration::has($name)) {
                putenv("$name=$value");
            }
        }
        $raw = getenv('OTEL_PROPAGATORS');
        $propagators = $raw === false ? ['baggage'] : array_map(static fn(string $p): string => strtolower(trim($p)), explode(',', $raw));
        if (!in_array('baggage', $propagators, true)) {
            self::logWarning('OTEL_PROPAGATORS has no `baggage`: the conversation identity will not cross service boundaries');
        }
        Registry::registerSpanExporterFactory('otlp_proto_http', SpanExporterFactory::class, true);
        $exporter = (new ExporterFactory())->create();
        $builder = (new TracerProviderBuilder())
            ->setResource(self::resource())
            ->setSampler((new SamplerFactory())->create())
            ->addSpanProcessor(new IdentityProcessor());
        if ($exporter !== null) {
            $builder->addSpanProcessor((new SpanProcessorFactory())->create($exporter));
        }
        self::$installed = self::withoutAttributeLimit($builder->build(...));
        ShutdownHandler::register(self::$installed->shutdown(...));

        return self::$installed;
    }

    /**
     * Build a provider with no span attribute count limit (the OpenTelemetry default is 128), unless the user
     * set one. The SDK cannot say "unlimited", so the limit is `PHP_INT_MAX`; the variable is set only while
     * `$build` runs, because the builder of the OpenTelemetry SDK takes no span limits.
     *
     * @param \Closure(): TracerProviderInterface $build
     */
    private static function withoutAttributeLimit(\Closure $build): TracerProviderInterface
    {
        $name = 'OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT';
        if (Configuration::has($name) || Configuration::has('OTEL_ATTRIBUTE_COUNT_LIMIT')) {
            return $build();
        }
        $before = getenv($name);
        putenv("$name=" . PHP_INT_MAX);
        try {
            return $build();
        } finally {
            putenv($before === false ? $name : "$name=$before");
        }
    }

    /** Service, `OTEL_RESOURCE_ATTRIBUTES` and `telemetry.sdk.*`; no host or process detector (sdk-spec 3). */
    private static function resource(): ResourceInfo
    {
        $base = (new Detectors\Composite([new Detectors\Environment(), new Detectors\Sdk(), new Detectors\Service()]))->getResource();

        return $base->merge(ResourceInfo::create(Attributes::create([
            'telemetry.distro.name' => self::DISTRO_NAME,
            Semconv::RESOURCE_SEMCONV_VERSION => Semconv::SEMCONV_VERSION,
            'telemetry.distro.version' => InstalledVersions::getPrettyVersion(self::DISTRO_NAME) ?? 'unknown',
        ])));
    }
}
