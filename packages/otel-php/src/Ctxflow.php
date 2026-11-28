<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Composer\InstalledVersions;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Instrumentation\Configurator;
use OpenTelemetry\API\Globals;
use OpenTelemetry\Contrib\Otlp\SpanExporterFactory;
use OpenTelemetry\SDK\Common\Attribute\Attributes;
use OpenTelemetry\SDK\Common\Configuration\Configuration;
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
use RuntimeException;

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
     * @throws \InvalidArgumentException on an invalid `CTXFLOW_*` value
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
        $provider = self::build();
        Sdk::builder()->setTracerProvider($provider)
            ->setPropagator((new PropagatorFactory())->create())
            ->buildAndRegisterGlobal();

        return $provider;
    }

    /** Zero-code: replaces the initializer of `SdkAutoloader` with the ctxflow pipeline. */
    public static function bootstrap(): void
    {
        if (!SdkAutoloader::isEnabled() || Sdk::isDisabled() || Configuration::has('OTEL_CONFIG_FILE')) {
            return; // nothing to install: the OpenTelemetry autoloader does what it does
        }
        Config::fromEnv(); // fail at start-up, not inside the lazy initializer (which only logs)
        Globals::reset(); // @internal, but it is how an initializer is replaced
        Globals::registerInitializer(static fn(Configurator $c): Configurator => $c
            ->withTracerProvider(self::build())
            ->withPropagator((new PropagatorFactory())->create()));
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
        $propagators = array_map(static fn(string $p): string => strtolower(trim($p)), Configuration::getList('OTEL_PROPAGATORS', ['baggage']));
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
        self::$installed = $builder->build();
        ShutdownHandler::register(self::$installed->shutdown(...));

        return self::$installed;
    }

    /** Service, `OTEL_RESOURCE_ATTRIBUTES` and `telemetry.sdk.*`; no host or process detector (sdk-spec 3). */
    private static function resource(): ResourceInfo
    {
        $base = (new Detectors\Composite([new Detectors\Environment(), new Detectors\Sdk(), new Detectors\Service()]))->getResource();

        return $base->merge(ResourceInfo::create(Attributes::create([
            'telemetry.distro.name' => self::DISTRO_NAME,
            'telemetry.distro.version' => InstalledVersions::getPrettyVersion(self::DISTRO_NAME) ?? 'unknown',
        ])));
    }
}
