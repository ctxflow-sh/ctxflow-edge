<?php

declare(strict_types=1);

/**
 * PHP conformance driver: plays one scenario with `Ctxflow::init()` and the OTel API.
 *
 * Usage: `php run.php <scenario.json>`. The harness sets the environment (the scenario `env` and
 * `OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
 * section 7. Needs `composer install` in `packages/otel-php`. A scenario with a `stub` also starts
 * a local stub of the OpenAI API (`openai-stub.php`) for its `openai_chat` and `prism_text` steps.
 */

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;
use Ctxflow\Otel\Instrumentation\Prism\CtxflowPrismServiceProvider;
use Illuminate\Config\Repository;
use Illuminate\Foundation\Application;
use Illuminate\Support\Facades\Facade;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\TracerInterface;
use Prism\Prism\Exceptions\PrismException;
use Prism\Prism\Facades\Prism;
use Prism\Prism\PrismServiceProvider;
use Prism\Prism\Schema\ObjectSchema;
use Prism\Prism\Schema\StringSchema;
use Prism\Prism\Structured\PendingRequest as StructuredRequest;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

require __DIR__ . '/../../../packages/otel-php/vendor/autoload.php';

const OI_KIND = 'openinference.span.kind';
// Spans start at least 2 ms apart, so the order of their start times survives a 1 ms clock.
const CLOCK_STEP_US = 2000;

/**
 * A scenario is data: narrow a decoded JSON value, and fail loudly on a wrong shape.
 *
 * @return array<mixed>
 */
function arr(mixed $value): array
{
    return is_array($value) ? $value : throw new InvalidArgumentException('scenario: expected an object or list');
}

function text(mixed $value): string
{
    return is_string($value) ? $value : throw new InvalidArgumentException('scenario: expected a string');
}

/** @param array<mixed> $step */
function optionalText(array $step, string $key): ?string
{
    return isset($step[$key]) ? text($step[$key]) : null;
}

/**
 * @param array<mixed> $step
 * @return array<non-empty-string, mixed>
 */
function retrievalAttributes(array $step): array
{
    $attributes = [OI_KIND => 'RETRIEVER'];
    if (isset($step['query'])) {
        $attributes['input.value'] = text($step['query']);
    }
    foreach (arr($step['documents']) as $i => $doc) {
        $doc = arr($doc);
        $prefix = "retrieval.documents.$i.document";
        $attributes["$prefix.id"] = text($doc['id']);
        $attributes["$prefix.content"] = text($doc['text']);
        if (isset($doc['score'])) {
            $attributes["$prefix.score"] = $doc['score'];
        }
    }

    return $attributes;
}

/**
 * @param array<mixed> $step
 * @return array<non-empty-string, mixed>
 */
function llmAttributes(array $step): array
{
    $attributes = [
        OI_KIND => 'LLM',
        'llm.output_messages.0.message.role' => 'assistant',
        'llm.output_messages.0.message.content' => text($step['output']),
    ];
    if (isset($step['model'])) {
        $attributes['llm.model_name'] = text($step['model']);
    }
    if (isset($step['prompt'])) {
        $attributes['input.value'] = text($step['prompt']);
    }

    return $attributes;
}

/**
 * Start the stub of the OpenAI API (`php -S` with openai-stub.php) on a free local port.
 *
 * @return array{resource, string} the process and the base URI of the API
 */
function startOpenAiStub(string $scenarioPath): array
{
    $probe = stream_socket_server('tcp://127.0.0.1:0') ?: throw new RuntimeException('no free port');
    $port = (int) substr((string) stream_socket_get_name($probe, false), strlen('127.0.0.1:'));
    fclose($probe);
    $process = proc_open(
        [PHP_BINARY, '-S', "127.0.0.1:$port", __DIR__ . '/openai-stub.php'],
        [1 => ['file', '/dev/null', 'w'], 2 => ['file', '/dev/null', 'w']],
        $pipes,
        null,
        [...getenv(), 'CTXFLOW_STUB_SCENARIO' => $scenarioPath],
    );
    if (!is_resource($process)) {
        throw new RuntimeException('cannot start the OpenAI stub');
    }
    for ($try = 0; $try < 100; $try++) {
        $socket = @fsockopen('127.0.0.1', $port);
        if ($socket !== false) {
            fclose($socket);

            return [$process, "http://127.0.0.1:$port/v1"];
        }
        usleep(50_000);
    }
    proc_terminate($process);
    throw new RuntimeException('the OpenAI stub did not start');
}

/**
 * Call the real openai-php/client, built by the instrumentation, against the stub.
 *
 * @param array<mixed> $step
 */
function openAiCall(array $step, ?string $baseUri): void
{
    $client = OpenAiInstrumentation::factory()->withApiKey('sk-conformance')->withBaseUri($baseUri ?? throw new InvalidArgumentException('scenario: openai_chat needs `stub`'))->make();
    $model = text($step['model']);
    $system = optionalText($step, 'system');
    $prompt = text($step['prompt']);
    try {
        if (($step['api'] ?? 'chat') === 'responses') {
            $client->responses()->create(['model' => $model, 'input' => $prompt] + ($system === null ? [] : ['instructions' => $system]));
        } else {
            $messages = $system === null ? [] : [['role' => 'system', 'content' => $system]];
            $client->chat()->create(['model' => $model, 'messages' => [...$messages, ['role' => 'user', 'content' => $prompt]]]);
        }
    } catch (Throwable $e) {
        // The exception the app sees is the library's own, untouched by the instrumentation.
        if (($step['expect_error'] ?? false) !== true || !str_starts_with($e::class, 'OpenAI\\Exceptions\\')) {
            throw $e;
        }

        return;
    }
    if (($step['expect_error'] ?? false) === true) {
        throw new RuntimeException('scenario: the call had to fail');
    }
}

/**
 * Call the real Prism (OpenAI provider) against the stub. Prism needs a Laravel container: the smallest one
 * is an `Application` with a config repository and the two service providers that Laravel's package
 * discovery would register (Prism's and ctxflow's).
 *
 * @param array<mixed> $step
 */
function prismCall(array $step, ?string $baseUri): void
{
    static $booted = false;
    if (!$booted) {
        $app = new Application(sys_get_temp_dir());
        Facade::setFacadeApplication($app);
        $app->instance('config', new Repository([]));
        $app->register(PrismServiceProvider::class);
        $app->register(CtxflowPrismServiceProvider::class);
        $booted = true;
    }
    $request = ($step['structured'] ?? false) === true
        ? Prism::structured()->withSchema(new ObjectSchema('reply', 'The reply', [new StringSchema('answer', 'The answer')], ['answer']))
        : Prism::text();
    $system = optionalText($step, 'system');
    $request = $request
        ->using('openai', text($step['model']), ['api_key' => 'sk-conformance', 'url' => $baseUri ?? throw new InvalidArgumentException('scenario: prism_text needs `stub`')])
        ->withPrompt(text($step['prompt']));
    if ($system !== null) {
        $request = $request->withSystemPrompt($system);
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
}

/** @param array<mixed> $steps */
function runSteps(TracerInterface $tracer, array $steps, ?string $openAiUri = null): void
{
    foreach ($steps as $step) {
        runStep($tracer, arr($step), $openAiUri);
    }
}

/** @param array<mixed> $step */
function runStep(TracerInterface $tracer, array $step, ?string $openAiUri): void
{
    $op = text($step['op']);
    if ($op === 'conversation') {
        conversation(
            static fn() => runSteps($tracer, arr($step['steps']), $openAiUri),
            text($step['id']),
            optionalText($step, 'user_id'),
            optionalText($step, 'session_id'),
            $step['turn'] ?? null,
        );

        return;
    }
    if ($op === 'agent_turn') {
        agentTurn(static fn() => runSteps($tracer, arr($step['steps']), $openAiUri), text($step['agent']));

        return;
    }
    if ($op === 'openai_chat') {
        usleep(CLOCK_STEP_US);
        openAiCall($step, $openAiUri); // the span is made by the instrumentation

        return;
    }
    if ($op === 'prism_text') {
        usleep(CLOCK_STEP_US);
        prismCall($step, $openAiUri); // the span is made by the instrumentation

        return;
    }
    $attributes = match ($op) {
        'span' => arr($step['attributes'] ?? []),
        'retrieval' => retrievalAttributes($step),
        'llm' => llmAttributes($step),
        default => throw new InvalidArgumentException("unknown step '$op'"),
    };
    $name = optionalText($step, 'name') ?? ['retrieval' => 'retrieve', 'llm' => 'generate'][$op] ?? '';
    if ($name === '') {
        throw new InvalidArgumentException('scenario: a span needs a name');
    }
    usleep(CLOCK_STEP_US);
    $span = $tracer->spanBuilder($name)->startSpan();
    foreach ($attributes as $key => $value) {
        if ($key === '' || !(is_scalar($value) || is_array($value))) {
            throw new InvalidArgumentException('scenario: bad attribute');
        }
        $span->setAttribute((string) $key, $value);
    }
    $scope = $span->activate();
    try {
        runSteps($tracer, arr($step['steps'] ?? []), $openAiUri);
    } finally {
        $scope->detach();
        $span->end();
    }
}

$scenario = arr(json_decode((string) file_get_contents($argv[1] ?? ''), true, 512, JSON_THROW_ON_ERROR));
$provider = Ctxflow::init();
$stub = isset($scenario['stub']) ? startOpenAiStub((string) realpath($argv[1] ?? '')) : null;
try {
    runSteps(Globals::tracerProvider()->getTracer('ctxflow-conformance'), arr($scenario['steps']), $stub[1] ?? null);
} finally {
    if ($stub !== null) {
        proc_terminate($stub[0]);
        proc_close($stub[0]);
    }
}
$provider->shutdown();
