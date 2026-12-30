<?php

declare(strict_types=1);

/**
 * PHP conformance driver: plays one scenario with `Ctxflow::init()` and the OTel API.
 *
 * Usage: `php run.php <scenario.json>`. The harness sets the environment (the scenario `env` and
 * `OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
 * section 7. Needs `composer install` in the PHP packages. A scenario with a `stub` also starts
 * a local stub of the provider APIs (`openai-stub.php`) for its library steps (`openai.php`, `llphant.php`, `neuron.php`
 * and `prism.php` play them).
 */

use Ctxflow\Otel\Artifact;
use Ctxflow\Otel\AgentTurn;
use Ctxflow\Otel\Bytes;
use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Pipeline;
use Ctxflow\Otel\SelectionStep;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\TracerInterface;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;
use function Ctxflow\Otel\dataWriteSpan;
use function Ctxflow\Otel\pipeline;
use function Ctxflow\Otel\selection;
use function Ctxflow\Otel\selectionSpan;
use function Ctxflow\Otel\sourceModifiedAt;
use function Ctxflow\Otel\sourceModifiedAtAttributes;
use function Ctxflow\Otel\step;
use function Ctxflow\Otel\tool;

/**
 * The package of each library step. One vendor tree per process (two would mix dependency versions): the tree of
 * the library the scenario uses, which brings the base SDK, else the tree of the base package.
 */
const LIBRARY_PACKAGES = [
    'openai_chat' => 'otel-openai',
    'llphant_chat' => 'otel-llphant',
    'llphant_embed' => 'otel-llphant',
    'neuron_agent' => 'otel-neuron',
    'prism_text' => 'otel-prism',
];

preg_match_all('/"op"\s*:\s*"(' . implode('|', array_keys(LIBRARY_PACKAGES)) . ')"/', (string) file_get_contents($argv[1] ?? ''), $library);
$packages = array_values(array_unique(array_map(static fn(string $op): string => LIBRARY_PACKAGES[$op], $library[1])));
if (count($packages) > 1) {
    throw new RuntimeException('a scenario can use one library package, not ' . implode(' and ', $packages));
}
$package = $packages[0] ?? 'otel-php';
$autoload = __DIR__ . "/../../../packages/$package/vendor/autoload.php";
if (!is_file($autoload)) {
    throw new RuntimeException("the scenario needs `composer install` in packages/$package");
}
require $autoload;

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
 * Play an `openai_chat` step (the code is in `openai.php`, loaded for a scenario that has the step).
 *
 * @param array<mixed> $step
 */
function openAiCall(array $step, ?string $baseUri): void
{
    static $run = null;
    $run ??= require __DIR__ . '/openai.php';
    if (!is_callable($run)) {
        throw new RuntimeException('openai.php must return a callable');
    }
    $run($step, $baseUri ?? throw new InvalidArgumentException('scenario: openai_chat needs `stub`'));
}

/**
 * Play a `prism_text` step (the code is in `prism.php`, loaded for a scenario that has the step).
 *
 * @param array<mixed> $step
 */
function prismCall(array $step, ?string $baseUri): void
{
    static $run = null;
    $run ??= require __DIR__ . '/prism.php';
    if (!is_callable($run)) {
        throw new RuntimeException('prism.php must return a callable');
    }
    $run($step, $baseUri ?? throw new InvalidArgumentException('scenario: prism_text needs `stub`'));
}

/**
 * Play a `neuron_agent` step (the code is in `neuron.php`, loaded for a scenario that has the step).
 *
 * @param array<mixed> $step
 */
function neuronAgentRun(array $step, ?string $baseUri): void
{
    static $run = null;
    $run ??= require __DIR__ . '/neuron.php';
    if (!is_callable($run)) {
        throw new RuntimeException('neuron.php must return a callable');
    }
    $run($step, $baseUri ?? throw new InvalidArgumentException('scenario: neuron_agent needs `stub`'));
}

/**
 * Play a `llphant_chat` or `llphant_embed` step (the code is in `llphant.php`, loaded for a scenario that has the step).
 *
 * @param array<mixed> $step
 */
function llphantCall(array $step, ?string $baseUri): void
{
    static $run = null;
    $run ??= require __DIR__ . '/llphant.php';
    if (!is_callable($run)) {
        throw new RuntimeException('llphant.php must return a callable');
    }
    $run($step, $baseUri ?? throw new InvalidArgumentException('scenario: an llphant step needs `stub`'));
}

/** A value of a scenario as the SDK takes it: bytes and artifacts are wrapped in the file. */
function stepValue(mixed $raw): mixed
{
    if (!is_array($raw)) {
        return $raw;
    }
    if (isset($raw['bytes_hex'])) {
        return new Bytes((string) hex2bin(text($raw['bytes_hex'])));
    }
    if (isset($raw['artifact'])) {
        $artifact = arr($raw['artifact']);

        return new Artifact(text($artifact['kind']), $artifact['id'], optionalText($artifact, 'hash'));
    }

    return $raw;
}

/** The error a `pipeline` step throws inside the block, for the driver to swallow. */
final class ScenarioError extends RuntimeException {}

/**
 * Play a `pipeline` of the scenario with the real `pipeline()` of the SDK: the children, then the outputs, then the
 * error. PHP has no async form, so `async` is played as a normal block.
 *
 * @param array<mixed> $spec
 */
function runPipeline(TracerInterface $tracer, array $spec, ?string $openAiUri): void
{
    usleep(CLOCK_STEP_US);
    $inputs = array_map(stepValue(...), arr($spec['inputs'] ?? []));
    $attempt = $spec['attempt'] ?? null;
    $block = static function (Pipeline $running) use ($tracer, $spec, $openAiUri): void {
        runSteps($tracer, arr($spec['steps'] ?? []), $openAiUri);
        foreach (arr($spec['outputs'] ?? []) as $output) {
            $output = arr($output);
            $running->output(stepValue($output['value']), isset($output['derived_from']) ? array_map(stepValue(...), arr($output['derived_from'])) : null);
        }
        if (isset($spec['error'])) {
            throw new ScenarioError(text($spec['error']));
        }
    };
    try {
        if ($spec['op'] === 'step') {
            step($block, text($spec['name']), $inputs, is_int($attempt) ? $attempt : null, ($spec['propagate'] ?? false) === true);
        } else {
            pipeline(
                $block,
                text($spec['id']),
                optionalText($spec, 'name'),
                optionalText($spec, 'parent'),
                optionalText($spec, 'step'),
                $inputs,
                is_int($attempt) ? $attempt : null,
                ($spec['propagate'] ?? false) === true,
            );
        }
    } catch (ScenarioError) {
        // the span ended with the error; the scenario goes on
    }
}

/**
 * A `selection` step: the wrapped function, or with `block` `selectionSpan`.
 *
 * @param array<mixed> $spec
 */
function runSelection(array $spec): void
{
    // With `pair` the step receives the two entry list of the item and that number.
    $items = array_map(static function (mixed $raw): mixed {
        $item = arr($raw);
        if (!isset($item['pair'])) {
            return $item;
        }
        $score = $item['pair'];
        unset($item['pair']);

        return [$item, $score];
    }, array_values(arr($spec['items'])));
    $kept = array_map(static fn(mixed $k): mixed => is_int($k) ? $items[$k] : text($k), array_values(arr($spec['keep'])));
    $fail = static function () use ($spec): void {
        if (isset($spec['error'])) {
            throw new ScenarioError(text($spec['error']));
        }
    };
    $name = text($spec['name']);
    $reason = optionalText($spec, 'reason');
    $source = optionalText($spec, 'source');
    try {
        if (($spec['block'] ?? false) === true) {
            selectionSpan(static function (SelectionStep $step) use ($kept, $fail): void {
                $step->keep($kept);
                $fail();
            }, $name, $items, $reason, $source);
        } else {
            selection(static function (array $received) use ($kept, $fail): array {
                $fail();

                return $kept;
            }, $name, $reason, $source)($items);
        }
    } catch (ScenarioError) {
        // the step ended with the error; the scenario goes on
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
        usleep(CLOCK_STEP_US);
        try {
            conversation(
                static function (?AgentTurn $turn = null) use ($tracer, $step, $openAiUri): void {
                    if ($turn !== null && isset($step['input'])) {
                        $turn->setInput(text($step['input']));
                    }
                    runSteps($tracer, arr($step['steps']), $openAiUri);
                    if ($turn !== null && isset($step['output'])) {
                        $turn->setOutput(text($step['output']));
                    }
                    if (isset($step['error'])) {
                        throw new ScenarioError(text($step['error']));
                    }
                },
                text($step['id']),
                optionalText($step, 'end_user_id'),
                optionalText($step, 'title'),
                ($step['propagate'] ?? false) === true,
                optionalText($step, 'turn'),
            );
        } catch (ScenarioError) {
            // the block ended with the error; the scenario goes on
        }

        return;
    }
    if ($op === 'pipeline' || $op === 'step') {
        runPipeline($tracer, $step, $openAiUri);

        return;
    }
    if ($op === 'data_write') {
        usleep(CLOCK_STEP_US);
        dataWriteSpan(
            static fn() => runSteps($tracer, arr($step['steps'] ?? []), $openAiUri),
            text($step['source']),
            arr($step['ids']),
        );

        return;
    }
    if ($op === 'agent_turn') {
        usleep(CLOCK_STEP_US);
        try {
            agentTurn(static function (AgentTurn $turn) use ($tracer, $step, $openAiUri): void {
                if (isset($step['input'])) {
                    $turn->setInput(text($step['input']));
                }
                runSteps($tracer, arr($step['steps']), $openAiUri);
                if (isset($step['output'])) {
                    $turn->setOutput(text($step['output']));
                }
                if (isset($step['error'])) {
                    throw new ScenarioError(text($step['error']));
                }
            }, text($step['agent']));
        } catch (ScenarioError) {
            // the turn ended with the error; the scenario goes on
        }

        return;
    }
    if ($op === 'tool') {
        usleep(CLOCK_STEP_US);
        try {
            tool(static function () use ($tracer, $step, $openAiUri): void {
                runSteps($tracer, isset($step['steps']) ? arr($step['steps']) : [], $openAiUri);
                if (isset($step['error'])) {
                    throw new ScenarioError(text($step['error']));
                }
            }, text($step['name']), optionalText($step, 'call_id'));
        } catch (ScenarioError) {
            // the tool ended with the error; the scenario goes on
        }

        return;
    }
    if ($op === 'openai_chat') {
        usleep(CLOCK_STEP_US);
        openAiCall($step, $openAiUri); // the span is made by the instrumentation

        return;
    }
    if ($op === 'prism_text') {
        usleep(CLOCK_STEP_US);
        prismCall($step, $openAiUri); // the spans are made by the instrumentation

        return;
    }
    if ($op === 'neuron_agent') {
        usleep(CLOCK_STEP_US);
        neuronAgentRun($step, $openAiUri); // the spans are made by the instrumentation

        return;
    }
    if ($op === 'llphant_chat') {
        usleep(CLOCK_STEP_US);
        llphantCall($step, $openAiUri); // the spans are made by the instrumentation

        return;
    }
    if ($op === 'llphant_embed') {
        usleep(CLOCK_STEP_US);
        llphantCall($step, $openAiUri); // the span is made by the instrumentation

        return;
    }
    if ($op === 'selection') {
        usleep(CLOCK_STEP_US);
        runSelection($step);

        return;
    }
    if ($op === 'source_modified_at') {
        sourceModifiedAt($step['value'], static fn() => runSteps($tracer, arr($step['steps']), $openAiUri));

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
    // The ingestion spans have the scope of the reference's ingestion extras.
    $opener = str_starts_with($name, 'ingest.') ? Globals::tracerProvider()->getTracer('ctxflow_otel.ingest') : $tracer;
    $builder = $opener->spanBuilder($name);
    if (array_key_exists('source_modified_at', $step)) {
        $builder->setAttributes(sourceModifiedAtAttributes($step['source_modified_at']));
    }
    $span = $builder->startSpan();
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
