<?php

declare(strict_types=1);

/**
 * The `prism_text` step of the PHP driver: a call with the real Laravel Prism (OpenAI provider) to the stub.
 * Needs the Composer autoloader of `packages/otel-prism` (loaded by run.php). Prism needs a Laravel
 * container: the smallest one is an `Application` with a config repository and the two service providers
 * that Laravel's package discovery would register (Prism's and ctxflow's). Returns the function that plays a step.
 */

use Ctxflow\Otel\Instrumentation\Prism\CtxflowPrismServiceProvider;
use Illuminate\Config\Repository;
use Illuminate\Foundation\Application;
use Illuminate\Support\Facades\Facade;
use Prism\Prism\Exceptions\PrismException;
use Prism\Prism\Facades\Prism;
use Prism\Prism\Facades\Tool;
use Prism\Prism\PrismServiceProvider;
use Prism\Prism\Schema\ObjectSchema;
use Prism\Prism\Schema\StringSchema;
use Prism\Prism\Structured\PendingRequest as StructuredRequest;

/**
 * @param array<mixed> $step
 */
return static function (array $step, string $baseUri): void {
    static $booted = false;
    if (!$booted) {
        $app = new Application(sys_get_temp_dir());
        Facade::setFacadeApplication($app);
        $app->instance('config', new Repository([]));
        $app->register(PrismServiceProvider::class);
        $app->register(CtxflowPrismServiceProvider::class);
        $booted = true;
    }
    $text = static fn(mixed $value): string => is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
    $request = ($step['structured'] ?? false) === true
        ? Prism::structured()->withSchema(new ObjectSchema('reply', 'The reply', [new StringSchema('answer', 'The answer')], ['answer']))
        : Prism::text();
    $request = $request
        ->using('openai', $text($step['model']), ['api_key' => 'sk-conformance', 'url' => $baseUri])
        ->withPrompt($text($step['prompt']))
        ->withMaxSteps(3);
    if (isset($step['system'])) {
        $request = $request->withSystemPrompt($text($step['system']));
    }
    if (($step['with_tool'] ?? false) === true) { // the model of the step calls it, the stub then answers `<model>+tool_result`
        $request = $request->withTools([
            Tool::as('warranty_lookup')->for('The warranty of a product')->withStringParameter('sku', 'The product sku')->using(static fn(string $sku): string => "$sku: 24 months"),
        ]);
    }
    try {
        $request instanceof StructuredRequest ? $request->asStructured() : $request->asText();
    } catch (Throwable $e) {
        // The exception the app sees is Prism's own, untouched by the instrumentation.
        if (($step['expect_error'] ?? false) !== true || !$e instanceof PrismException) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the call had to fail');
    }
};
