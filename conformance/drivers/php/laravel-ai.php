<?php

declare(strict_types=1);

/**
 * The `laravel_ai_agent` step of the PHP driver: one run of a real agent of the Laravel AI SDK (OpenAI
 * provider, Responses API, pointed at the stub). Needs the Composer autoloader of `packages/otel-laravel-ai`
 * (loaded by run.php). laravel/ai needs a Laravel container: the smallest one is an `Application` with a
 * config repository, an exception handler (laravel/ai reports a failing tool) and the two service providers
 * that package discovery would register. Returns the function that plays a step.
 */

use Ctxflow\Otel\Instrumentation\LaravelAi\CtxflowLaravelAiServiceProvider;
use Illuminate\Config\Repository;
use Illuminate\Contracts\Debug\ExceptionHandler;
use Illuminate\Foundation\Application;
use Illuminate\Http\Client\RequestException;
use Illuminate\Support\Facades\Facade;
use Laravel\Ai\AiServiceProvider;
use Laravel\Ai\Exceptions\AiException;
use Symfony\Component\HttpFoundation\Response;

require_once __DIR__ . '/laravel-ai-classes.php';

/**
 * @param array<mixed> $step
 */
return static function (array $step, string $baseUri): void {
    static $booted = false;
    if (!$booted) {
        $app = new Application(sys_get_temp_dir());
        Facade::setFacadeApplication($app);
        $app->instance('config', new Repository(['ai' => [
            'default' => 'openai',
            'providers' => ['openai' => ['driver' => 'openai', 'name' => 'openai', 'key' => 'sk-conformance', 'url' => $baseUri]],
        ]]));
        $app->instance(ExceptionHandler::class, new class implements ExceptionHandler {
            public function report(Throwable $e): void {}

            public function shouldReport(Throwable $e): bool
            {
                return false;
            }

            public function render($request, Throwable $e): Response
            {
                return new Response('', 500);
            }

            public function renderForConsole($output, Throwable $e): void {}
        });
        $app->register(AiServiceProvider::class);
        $app->register(CtxflowLaravelAiServiceProvider::class);
        $app->boot();
        $booted = true;
    }
    // A scenario is data: a wrong shape fails loudly. (Self-contained: run.php is not part of every analysis.)
    $text = static fn(mixed $value): string => is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
    $tools = [];
    if (isset($step['tool'])) {
        $tool = is_array($step['tool']) ? $step['tool'] : throw new InvalidArgumentException('scenario: expected an object');
        $tools[] = new ConformanceLaravelTool($text($tool['name'] ?? null), $text($tool['description'] ?? null), $text($tool['result'] ?? null), ($tool['fail'] ?? false) === true);
    }
    $agent = new ConformanceLaravelAgent($text($step['agent'] ?? null), $text($step['system'] ?? null), $tools);
    try {
        $agent->prompt($text($step['prompt'] ?? null), model: $text($step['model'] ?? null));
    } catch (RequestException|AiException $e) {
        // The exception the app sees is laravel/ai's own, untouched by the instrumentation.
        if (($step['expect_error'] ?? false) !== true) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the run had to fail');
    }
};
