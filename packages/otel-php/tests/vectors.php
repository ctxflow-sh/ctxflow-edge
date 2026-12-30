<?php

declare(strict_types=1);

/**
 * Tier 1: runs the language-neutral vectors `config.json`, `identity.json`, `data-read.json`, `data-write.json`, `data-operation.json`, `plain-value.json`, `step.json`, `text-hash.json`, `source-hash.json`, `as-id.json`, `chunk-text-hashes.json`, `chunk-id.json` and `source-modified-at.json` against the SDK.
 * Usage: `php tests/vectors.php`. Exits with 1 and lists the failed cases when any case fails.
 */

namespace Ctxflow\Otel\Tests;

use Ctxflow\Otel\Config;
use Ctxflow\Otel\Artifact;
use Ctxflow\Otel\Bytes;
use Ctxflow\Otel\Conversation;
use Ctxflow\Otel\DataOperation;
use Ctxflow\Otel\DataRead;
use Ctxflow\Otel\DataWrite;
use Ctxflow\Otel\Hash;
use Ctxflow\Otel\IdentityProcessor;
use Ctxflow\Otel\Pipeline;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\API\Baggage\Entry;
use OpenTelemetry\API\LoggerHolder;
use OpenTelemetry\Context\Context;
use OpenTelemetry\API\Instrumentation\ContextKeys;
use OpenTelemetry\SDK\Trace\SpanDataInterface;
use OpenTelemetry\SDK\Trace\SpanExporter\InMemoryExporter;
use OpenTelemetry\SDK\Trace\SpanProcessor\SimpleSpanProcessor;
use OpenTelemetry\SDK\Trace\TracerProvider;
use Psr\Log\AbstractLogger;
use RuntimeException;

require __DIR__ . '/../vendor/autoload.php';

/**
 * Narrow a decoded JSON value to an object (or list): the vectors are data, so a wrong shape is a failure.
 *
 * @return array<mixed>
 */
function obj(mixed $value): array
{
    return is_array($value) ? $value : throw new RuntimeException('vector: expected an object or list');
}

function str(mixed $value): string
{
    return is_string($value) ? $value : throw new RuntimeException('vector: expected a string');
}

/** @return array<mixed> */
function vectors(string $name): array
{
    $text = file_get_contents(__DIR__ . "/../../semconv/src/ctxflow_semconv/conformance/$name.json");

    return obj(json_decode((string) $text, true, 512, JSON_BIGINT_AS_STRING | JSON_THROW_ON_ERROR));
}

/** Snake case argument name to the camel case name the SDK uses in its messages. */
function camel(string $name): string
{
    return lcfirst(str_replace('_', '', ucwords($name, '_')));
}

$failures = [];
$check = static function (string $case, mixed $expected, mixed $actual) use (&$failures): void {
    if ($expected !== $actual) {
        $failures[] = "$case: expected " . json_encode($expected) . ', got ' . json_encode($actual);
    }
};
$run = 0;

$config = vectors('config');
$check('otel_env_defaults', $config['otel_env_defaults'], Config::OTEL_ENV_DEFAULTS);
foreach (obj($config['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $env = [];
    foreach (obj($case['env']) as $name => $value) {
        $env[(string) $name] = str($value);
    }
    try {
        $c = Config::fromEnv($env);
        $actual = ['config' => [
            'deterministic_ids' => $c->deterministicIds,
        ]];
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => explode('=', $e->getMessage())[0]];
    }
    $check('config: ' . str($case['name']), $case['expected'], $actual);
}

/** Collects the warnings of the SDK log (PSR-3). */
$logger = new class extends AbstractLogger {
    /** @var list<string> */
    private array $lines = [];

    /** @return list<string> The lines logged since the last call. */
    public function drain(): array
    {
        [$lines, $this->lines] = [$this->lines, []];

        return $lines;
    }

    /**
     * Untyped parameters: valid for psr/log 1 and 3.
     *
     * @param mixed $message
     * @param array<mixed> $context
     */
    public function log($level, $message, array $context = []): void
    {
        $this->lines[] = is_string($message) || $message instanceof \Stringable ? (string) $message : '';
    }
};
LoggerHolder::set($logger);

// A block that marks no span warns once per helper and process; a span active or started inside is a mark.
++$run;
$exporter = new InMemoryExporter();
$provider = new TracerProvider([new IdentityProcessor(), new SimpleSpanProcessor($exporter)]);
$scope = Context::getCurrent()->with(ContextKeys::tracerProvider(), $provider)->activate();
\Ctxflow\Otel\ActiveSpan::resetOnceWarnings();
$logger->drain();
\Ctxflow\Otel\conversation(static fn(): null => \Ctxflow\Otel\agentTurn(static fn(): null => null, 'a'), 'c-1');
$request = $provider->getTracer('vectors')->spanBuilder('request')->startSpan();
$requestScope = $request->activate();
\Ctxflow\Otel\conversation(static fn(): null => \Ctxflow\Otel\pipeline(static fn(): null => null, 'p-1'), 'c-2');
$requestScope->detach();
$request->end();
// A reopen with the same id shares the mark of the outer block.
\Ctxflow\Otel\conversation(static fn(): null => \Ctxflow\Otel\conversation(static fn(): null => \Ctxflow\Otel\agentTurn(static fn(): null => null, 'a'), 'c-5'), 'c-5');
\Ctxflow\Otel\pipeline(static fn(): null => \Ctxflow\Otel\pipeline(static fn(): null => \Ctxflow\Otel\agentTurn(static fn(): null => null, 'a'), 'p-5'), 'p-5');
// A span is active but sampled out: it is still a span.
$sampledOut = (new TracerProvider([], new \OpenTelemetry\SDK\Trace\Sampler\AlwaysOffSampler()))->getTracer('vectors')->spanBuilder('request')->startSpan();
$sampledOutScope = $sampledOut->activate();
\Ctxflow\Otel\conversation(static fn(): null => \Ctxflow\Otel\pipeline(static fn(): null => null, 'p-6'), 'c-6');
$sampledOutScope->detach();
$sampledOut->end();
$check('marks: no warning when a span is marked', [], $logger->drain());
\Ctxflow\Otel\conversation(static fn(): null => null, 'c-3');
\Ctxflow\Otel\conversation(static fn(): null => null, 'c-4');
$warnings = $logger->drain();
$check('marks: one conversation warning', 1, count($warnings));
$check('marks: conversation warning text', true, str_contains($warnings[0] ?? '', 'conversation marked no span'));
\Ctxflow\Otel\pipeline(static fn(): null => null, 'p-2');
$warnings = $logger->drain();
$check('marks: one pipeline warning', 1, count($warnings));
$check('marks: pipeline warning text', true, str_contains($warnings[0] ?? '', 'pipeline marked no span'));
// A step with no pipeline around warns once per process; inside a pipeline it does not.
\Ctxflow\Otel\ActiveSpan::resetOnceWarnings();
$logger->drain();
\Ctxflow\Otel\pipeline(static fn(): null => \Ctxflow\Otel\step(static fn(): null => null, 'inside'), 'run-1');
$check('step: no warning inside a pipeline', [], $logger->drain());
\Ctxflow\Otel\step(static fn(): null => null, 'outside');
\Ctxflow\Otel\step(static fn(): null => null, 'outside');
$warnings = $logger->drain();
$check('step: one warning outside a pipeline, twice', 1, count($warnings));
$check('step: the text of the warning', true, str_contains($warnings[0] ?? '', 'belongs to no run'));
$scope->detach();

$identity = vectors('identity');
foreach (obj($identity['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $logger->drain();
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new IdentityProcessor(), new SimpleSpanProcessor($exporter)]);
    $builder = Baggage::getEmpty()->toBuilder();
    foreach (obj($case['baggage']) as $key => $value) {
        $builder->set((string) $key, $value);
    }
    $parent = $builder->build()->storeInContext(Context::getRoot());
    $provider->getTracer('vectors')->spanBuilder('s')->setParent($parent)->startSpan()->end();
    $span = $exporter->getSpans()[0] ?? null;
    $attributes = $span instanceof SpanDataInterface ? $span->getAttributes()->toArray() : ['no span' => true];
    ksort($attributes);
    $warnings = [];
    foreach ($logger->drain() as $line) {
        if (preg_match('/^Ignoring baggage (\S+)=/', $line, $m) === 1) {
            $warnings[] = $m[1];
        }
    }
    $check('identity: ' . str($case['name']), $case['expected'], ['attributes' => $attributes, 'warnings' => $warnings]);
}

foreach (obj($identity['conversation']) as $case) {
    $case = obj($case);
    ++$run;
    $args = obj($case['args']);
    try {
        $scope = Conversation::start(
            str($args['conversation_id']),
            isset($args['end_user_id']) ? str($args['end_user_id']) : null,
            isset($args['title']) ? str($args['title']) : null,
            ($args['propagate'] ?? false) === true,
        );
        $entries = [];
        foreach (Baggage::getCurrent()->getAll() as $key => $entry) {
            if ($entry instanceof Entry && is_string($key)) {
                $entries[$key] = $entry->getValue();
            }
        }
        $scope->detach();
        ksort($entries);
        $actual = ['baggage' => $entries];
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => explode(' ', $e->getMessage())[0]];
    }
    $expected = obj($case['expected']);
    if (isset($expected['error'])) {
        $expected['error'] = camel(str($expected['error']));
    }
    $check('conversation: ' . str($case['name']), $expected, $actual);
}
foreach (obj($identity['pipeline']) as $case) {
    $case = obj($case);
    ++$run;
    $args = obj($case['args']);
    $builder = Baggage::getEmpty()->toBuilder();
    foreach (obj($case['baggage']) as $key => $value) {
        $builder->set((string) $key, str($value));
    }
    $outer = $builder->build()->storeInContext(Context::getCurrent())->activate();
    try {
        $scope = Pipeline::start(
            str($args['pipeline_id']),
            isset($args['name']) ? str($args['name']) : null,
            isset($args['parent']) ? str($args['parent']) : null,
            propagate: ($args['propagate'] ?? false) === true,
        );
        $entries = [];
        foreach (Baggage::getCurrent()->getAll() as $key => $entry) {
            if ($entry instanceof Entry && is_string($key)) {
                $entries[$key] = $entry->getValue();
            }
        }
        $scope->end();
        ksort($entries);
        $actual = ['baggage' => $entries];
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => explode(' ', $e->getMessage())[0]];
    } finally {
        $outer->detach();
    }
    $expected = obj($case['expected']);
    if (isset($expected['error'])) {
        $expected['error'] = camel(str($expected['error']));
    }
    $check('pipeline: ' . str($case['name']), $expected, $actual);
}

/** A value of a vector as the SDK takes it: bytes and artifacts are wrapped in the file. */
function decode(mixed $raw): mixed
{
    if (is_array($raw) && array_keys($raw) === ['bytes_hex']) {
        return new Bytes((string) hex2bin(str($raw['bytes_hex'])));
    }
    if (is_array($raw) && array_keys($raw) === ['artifact']) {
        $artifact = obj($raw['artifact']);

        return new Artifact(str($artifact['kind']), $artifact['id'], $artifact['hash'] ?? null);
    }

    return $raw;
}

/** The name of the invalid argument: the message of the SDK starts with it. */
function argumentOf(InvalidArgumentException $e): string
{
    return rtrim(explode(' ', $e->getMessage())[0], ':');
}

/**
 * A list of values of a vector, decoded; null stays null.
 *
 * @return list<mixed>|null
 */
function decodeList(mixed $raw): ?array
{
    return $raw === null ? null : array_map(decode(...), array_values(obj($raw)));
}

$plainValue = vectors('plain-value');
foreach (obj($plainValue['cases']) as $case) {
    $case = obj($case);
    if (($case['beyond_int64'] ?? false) === true) {
        continue; // a reader of PHP gets text, not an int
    }
    ++$run;
    try {
        [$id, $basis] = Pipeline::plainValueId(decode($case['value']));
        $actual = ['id' => $id, 'basis' => $basis];
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => argumentOf($e)];
    }
    $check('plain_value_id: ' . str($case['name']), $case['expected'], $actual);
}
foreach (obj($plainValue['artifact']) as $case) {
    $case = obj($case);
    if (($case['beyond_int64'] ?? false) === true) {
        continue;
    }
    ++$run;
    $args = obj($case['args']);
    try {
        $artifact = new Artifact(str($args['kind']), $args['id'], $args['hash'] ?? null);
        $actual = ['kind' => $artifact->kind, 'id' => $artifact->id, 'hash' => $artifact->hash];
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => argumentOf($e)];
    }
    $check('artifact: ' . str($case['name']), $case['expected'], $actual);
}
foreach (obj(vectors('step')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $args = obj($case['args']);
    $inputs = isset($args['inputs']) && is_array($args['inputs']) ? decodeList($args['inputs']) : ($args['inputs'] ?? []);
    $outputs = [];
    foreach (obj($args['outputs'] ?? []) as $output) {
        $output = obj($output);
        $outputs[] = ['value' => decode($output['value']), 'derivedFrom' => decodeList($output['derived_from'] ?? null)];
    }
    $name = 'step: ' . str($case['name']);
    try {
        $actual = ['attributes' => Pipeline::attributes(str($args['name']), $inputs, $outputs, $args['attempt'] ?? null, $args['max_items'] ?? null)];
        ksort($actual['attributes']);
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => argumentOf($e)];
    }
    $check($name, $case['expected'], $actual);
    if (!isset($actual['attributes']) || isset($args['max_items'])) {
        continue; // the helper always uses the default limit
    }
    // `Pipeline::start()` with a step starts a `step <name>` span with the same attributes and the pipeline id.
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new SimpleSpanProcessor($exporter)]);
    $scope = Context::getCurrent()->with(ContextKeys::tracerProvider(), $provider)->activate();
    $attempt = $args['attempt'] ?? null;
    $running = Pipeline::start('run-1', null, null, str($args['name']), is_array($inputs) ? $inputs : [], is_int($attempt) ? $attempt : null);
    foreach ($outputs as $output) {
        $running->output($output['value'], $output['derivedFrom']);
    }
    $running->end();
    $scope->detach();
    $written = $exporter->getSpans()[0] ?? null;
    $attributes = $written instanceof SpanDataInterface ? $written->getAttributes()->toArray() : ['no span' => true];
    ksort($attributes);
    $check("$name (on the span)", ['ctxflow.pipeline.id' => 'run-1'] + obj(obj($case['expected'])['attributes']), $attributes);
    $check("$name (span name)", 'step ' . str($args['name']), $written instanceof SpanDataInterface ? $written->getName() : '');
}
foreach (obj(vectors('data-read')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $args = obj($case['args']);
    $actual = DataRead::attributes(
        $args['kind'] ?? null,
        $args['source'] ?? null,
        $args['ids'] ?? null,
        $args['versions'] ?? null,
        $args['status'] ?? null,
        $args['row_count'] ?? null,
        $args['truncated'] ?? null,
        $args['title'] ?? null,
    );
    ksort($actual);
    $name = 'data_read: ' . str($case['name']);
    $check($name, $case['expected'], $actual);
    // The wrapper writes the same attributes on the current span.
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new SimpleSpanProcessor($exporter)]);
    $span = $provider->getTracer('vectors')->spanBuilder('tool')->startSpan();
    $scope = $span->activate();
    DataRead::declare(
        $args['kind'] ?? null,
        $args['source'] ?? null,
        $args['ids'] ?? null,
        $args['versions'] ?? null,
        $args['status'] ?? null,
        $args['row_count'] ?? null,
        $args['truncated'] ?? null,
        $args['title'] ?? null,
    );
    $scope->detach();
    $span->end();
    $written = $exporter->getSpans()[0] ?? null;
    $attributes = $written instanceof SpanDataInterface ? $written->getAttributes()->toArray() : ['no span' => true];
    ksort($attributes);
    $check("$name (on the span)", $case['expected'], $attributes);
}
// Two calls on an ended span write nothing and log one warning (the warning is once per process, and no earlier case triggers it).
++$run;
$logger->drain();
$endedSpan = (new TracerProvider([]))->getTracer('vectors')->spanBuilder('tool')->startSpan();
$endedScope = $endedSpan->activate();
$endedSpan->end();
DataRead::declare('sql', 'client.customers', ['1']);
DataRead::declare('sql', 'client.customers', ['2']);
$endedScope->detach();
$warnings = $logger->drain();
$check('declare: one warning on an ended span', 1, count($warnings));
$check('declare: warning text', true, str_contains($warnings[0] ?? '', 'declareDataRead wrote nothing because the active span is not recording'));
foreach (obj(vectors('data-write')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $args = obj($case['args']);
    $actual = DataWrite::attributes($args['source'] ?? null, $args['ids'] ?? null, $args['versions'] ?? null);
    ksort($actual);
    $name = 'data_write: ' . str($case['name']);
    $check($name, $case['expected'], $actual);
    // The span helper starts a `data.write` span with the same attributes.
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new SimpleSpanProcessor($exporter)]);
    $scope = Context::getCurrent()->with(ContextKeys::tracerProvider(), $provider)->activate();
    DataWrite::span(static fn(): null => null, $args['source'] ?? null, $args['ids'] ?? null, $args['versions'] ?? null);
    $scope->detach();
    $written = $exporter->getSpans()[0] ?? null;
    $attributes = $written instanceof SpanDataInterface ? $written->getAttributes()->toArray() : ['no span' => true];
    ksort($attributes);
    $check("$name (on the span)", $case['expected'], $attributes);
    $check("$name (span name)", 'data.write', $written instanceof SpanDataInterface ? $written->getName() : '');
}
foreach (obj(vectors('data-operation')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $operation = obj($case['args'])['operation'] ?? null;
    $actual = DataOperation::attributes($operation);
    ksort($actual);
    $name = 'data_operation: ' . str($case['name']);
    $check($name, $case['expected'], $actual);
    // The wrapper writes the same attributes on the current span.
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new SimpleSpanProcessor($exporter)]);
    $span = $provider->getTracer('vectors')->spanBuilder('call')->startSpan();
    $scope = $span->activate();
    DataOperation::declare($operation);
    $scope->detach();
    $span->end();
    $written = $exporter->getSpans()[0] ?? null;
    $attributes = $written instanceof SpanDataInterface ? $written->getAttributes()->toArray() : ['no span' => true];
    ksort($attributes);
    $check("$name (on the span)", $case['expected'], $attributes);
}
foreach (obj(vectors('text-hash')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $text = str($case['text']);
    $name = 'text_hash: ' . json_encode($text);
    $check("$name (normalized)", $case['normalized'], Hash::normalizeText($text));
    $check("$name (hash)", $case['hash'], Hash::textHash($text));
    $check("$name (content_hash)", $case['hash'], Hash::contentHash($text));
}
foreach (obj(vectors('source-hash')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $name = 'source_hash: ' . str($case['data_hex']);
    $check($name, $case['hash'], Hash::sourceHash((string) hex2bin(str($case['data_hex']))));
    if (isset($case['text'])) {
        $check("$name (text)", $case['hash'], Hash::sourceHash(str($case['text'])));
    }
}
foreach (obj(vectors('as-id')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $check('as_id: ' . json_encode($case['value']), $case['id'], Hash::asId($case['value']));
}
foreach (obj(vectors('chunk-id')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $check(
        'chunk_id: ' . json_encode($case),
        $case['id'],
        Hash::chunkId(str($case['source_id']), str($case['source_version']), str($case['chunker_version']), is_int($case['ordinal']) ? $case['ordinal'] : str($case['ordinal'])),
    );
}
foreach (obj(vectors('chunk-text-hashes')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $texts = array_map(static fn(mixed $t): ?string => $t === null ? null : str($t), obj($case['texts']));
    $check('chunk_text_hashes: ' . json_encode($case['texts']), $case['hashes'], Hash::chunkTextHashes($texts));
}
// source-modified-at: each vector case in a process that has not warned yet.
foreach (obj(vectors('source-modified-at')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    \Ctxflow\Otel\ActiveSpan::resetOnceWarnings();
    $logger->drain();
    $attributes = \Ctxflow\Otel\sourceModifiedAtAttributes($case['value']);
    $check('source-modified-at: ' . str($case['name']), $case['expected'], ['attributes' => $attributes, 'warns' => count($logger->drain()) === 1]);
}

// A DateTimeInterface: microseconds only when not zero, the offset as +HH:MM (UTC when it has seconds), and
// the year in its own offset within 0001-9999.
$utc = new \DateTimeZone('UTC');
$dates = [
    'offset' => [new \DateTimeImmutable('2026-03-04T05:06:07+02:00'), '2026-03-04T05:06:07+02:00'],
    'mutable, UTC' => [new \DateTime('2026-03-04T05:06:07Z'), '2026-03-04T05:06:07+00:00'],
    'microseconds' => [new \DateTimeImmutable('2026-03-04T05:06:07.000120-05:30'), '2026-03-04T05:06:07.000120-05:30'],
    'offset with seconds' => [new \DateTimeImmutable('1890-01-01T12:00:00', new \DateTimeZone('Europe/Amsterdam')), '1890-01-01T11:40:28+00:00'],
    'first year in its own offset' => [new \DateTimeImmutable('0001-01-01T00:30:00+01:00'), '0001-01-01T00:30:00+01:00'],
    'last year in its own offset' => [new \DateTimeImmutable('9999-12-31T23:30:00-01:00'), '9999-12-31T23:30:00-01:00'],
    'year 0000' => [(new \DateTimeImmutable('now', $utc))->setDate(0, 12, 31), null],
    'year 10000' => [(new \DateTimeImmutable('now', $utc))->setDate(10000, 1, 1), null],
];
foreach ($dates as $name => [$date, $expected]) {
    ++$run;
    \Ctxflow\Otel\ActiveSpan::resetOnceWarnings();
    $logger->drain();
    $attributes = \Ctxflow\Otel\sourceModifiedAtAttributes($date);
    $check("source-modified-at date: $name", $expected === null ? [] : ['ctxflow.source_modified_at' => $expected], $attributes);
    $check("source-modified-at date: $name, warnings", $expected === null ? 1 : 0, count($logger->drain()));
}

// Refused values warn once per process.
++$run;
\Ctxflow\Otel\ActiveSpan::resetOnceWarnings();
$logger->drain();
\Ctxflow\Otel\sourceModifiedAtAttributes((new \DateTimeImmutable('now', $utc))->setDate(10000, 1, 1));
\Ctxflow\Otel\sourceModifiedAtAttributes('yesterday');
\Ctxflow\Otel\sourceModifiedAtAttributes(7);
$warnings = $logger->drain();
$check('source-modified-at: one warning for three refused values', 1, count($warnings));
$check('source-modified-at: the warning names the attribute', true, str_contains($warnings[0] ?? '', 'ctxflow.source_modified_at'));

// `conversation()` and `pipeline()` mark the spans of their block; a turn and a step each open a span.
/**
 * Run `$body` with a provider that has the identity processor, and return the finished spans by name.
 *
 * @param callable(\OpenTelemetry\API\Trace\TracerInterface): void $body
 * @return list<SpanDataInterface>
 */
function recorded(callable $body): array
{
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new IdentityProcessor(), new SimpleSpanProcessor($exporter)]);
    $scope = Context::getCurrent()->with(ContextKeys::tracerProvider(), $provider)->activate();
    try {
        $body($provider->getTracer('app'));
    } finally {
        $scope->detach();
    }

    $spans = [];
    foreach ($exporter->getSpans() as $span) {
        if ($span instanceof SpanDataInterface) {
            $spans[] = $span;
        }
    }

    return $spans;
}

/** @return array<string, string> the baggage of the current context */
function currentBaggage(): array
{
    $entries = [];
    foreach (Baggage::getCurrent()->getAll() as $key => $entry) {
        $value = $entry instanceof Entry ? $entry->getValue() : null;
        if (is_string($key) && is_string($value)) {
            $entries[$key] = $value;
        }
    }
    ksort($entries);

    return $entries;
}

function attr(SpanDataInterface $span, string $key): mixed
{
    return $span->getAttributes()->toArray()[$key] ?? null;
}

++$run;
$spans = recorded(static function () {
    \Ctxflow\Otel\conversation(static function (): void {
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
    }, 'conv-1', 'u1', 'Hello');
});
$check('conversation: two turns are two spans', 2, count($spans));
if (count($spans) === 2) {
    $check('conversation: no span of its own', ['invoke_agent bot', 'invoke_agent bot'], [$spans[0]->getName(), $spans[1]->getName()]);
    $check('conversation: a turn with no outer span is a root', [false, false], [$spans[0]->getParentContext()->isValid(), $spans[1]->getParentContext()->isValid()]);
    $check('conversation: two turns are two traces', true, $spans[0]->getTraceId() !== $spans[1]->getTraceId());
    foreach ($spans as $span) {
        $check('conversation: marks on a turn', ['conv-1', 'u1', 'Hello'], [attr($span, 'ctxflow.conversation.id'), attr($span, 'ctxflow.end_user.id'), attr($span, 'ctxflow.conversation.title')]);
    }
}

++$run;
$spans = recorded(static function ($tracer) {
    \Ctxflow\Otel\conversation(static function () use ($tracer): void {
        $request = $tracer->spanBuilder('request')->startSpan();
        $scope = $request->activate();
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
        $scope->detach();
        $request->end();
    }, 'conv-1');
});
$check('conversation: a turn inside an outer span is its child', 2, count($spans));
if (count($spans) === 2) {
    [$turn, $request] = $spans;
    $check('conversation: same trace as the outer span', $request->getTraceId(), $turn->getTraceId());
    $check('conversation: parent is the outer span', $request->getSpanId(), $turn->getParentSpanId());
    $check('conversation: mark on the child', 'conv-1', attr($turn, 'ctxflow.conversation.id'));
}

foreach ([true, false] as $propagate) {
    ++$run;
    $seen = [];
    $spans = recorded(static function () use ($propagate, &$seen) {
        \Ctxflow\Otel\conversation(static function () use (&$seen): void {
            $seen = currentBaggage();
            \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
        }, 'conv-1', 'u1', 'Hello', $propagate);
    });
    $label = 'conversation: propagate=' . json_encode($propagate);
    // The title is never in the baggage.
    $check("$label baggage", $propagate ? ['ctxflow.conversation.id' => 'conv-1', 'ctxflow.end_user.id' => 'u1'] : [], $seen);
    $check("$label marks on the span", ['conv-1', 'u1', 'Hello'], isset($spans[0]) ? [attr($spans[0], 'ctxflow.conversation.id'), attr($spans[0], 'ctxflow.end_user.id'), attr($spans[0], 'ctxflow.conversation.title')] : []);
}

++$run;
$spans = recorded(static function () {
    \Ctxflow\Otel\conversation(static function (): void {
        \Ctxflow\Otel\conversation(static function (): void {
            \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
        }, 'inner');
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
    }, 'outer', 'u-outer', 'Outer', true);
});
$check('conversation: a default block does not inherit the outer one', 2, count($spans));
if (count($spans) === 2) {
    $check('conversation: inner marks only', ['inner', null, null], [attr($spans[0], 'ctxflow.conversation.id'), attr($spans[0], 'ctxflow.end_user.id'), attr($spans[0], 'ctxflow.conversation.title')]);
    $check('conversation: outer marks back', ['outer', 'u-outer'], [attr($spans[1], 'ctxflow.conversation.id'), attr($spans[1], 'ctxflow.end_user.id')]);
}

foreach ([true, false] as $propagate) {
    ++$run;
    $spans = recorded(static function () use ($propagate) {
        \Ctxflow\Otel\pipeline(static function (Pipeline $block): void {
            $block->span() === null ?: throw new RuntimeException('a pipeline without a step has no span');
            \Ctxflow\Otel\pipeline(static function (): void {
                \Ctxflow\Otel\pipeline(static function (): void {}, 'run-1', step: 'b');
            }, 'run-1', step: 'a');
            \Ctxflow\Otel\pipeline(static function (): void {}, 'run-1', step: 'c');
        }, 'run-1', name: 'crm-sync', propagate: $propagate);
    });
    $label = 'pipeline: propagate=' . json_encode($propagate);
    $byName = [];
    foreach ($spans as $span) {
        $byName[$span->getName()] = $span;
    }
    ksort($byName);
    $check("$label steps only", ['step a', 'step b', 'step c'], array_keys($byName));
    if (count($byName) === 3) {
        $check("$label step a is a root", false, $byName['step a']->getParentContext()->isValid());
        $check("$label step c is a root", false, $byName['step c']->getParentContext()->isValid());
        $check("$label step b is a child of a", $byName['step a']->getSpanId(), $byName['step b']->getParentSpanId());
        $check("$label two traces", true, $byName['step a']->getTraceId() !== $byName['step c']->getTraceId());
        foreach ($byName as $name => $span) {
            $check("$label mark on $name", ['run-1', 'crm-sync'], [attr($span, 'ctxflow.pipeline.id'), attr($span, 'ctxflow.pipeline.name')]);
        }
    }
}

++$run;
$seen = [];
$spans = recorded(static function () use (&$seen) {
    \Ctxflow\Otel\pipeline(static function () use (&$seen): void {
        $seen[] = currentBaggage()['ctxflow.pipeline.id'] ?? null;
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
    }, 'run-1', name: 'job', propagate: true);
    \Ctxflow\Otel\pipeline(static function () use (&$seen): void {
        $seen[] = currentBaggage()['ctxflow.pipeline.id'] ?? null;
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
    }, 'run-2', name: 'job2');
});
$check('pipeline: baggage only when propagated', ['run-1', null], $seen);
$check('pipeline: marks reach child spans', 2, count($spans));
if (count($spans) === 2) {
    $check('pipeline: marks on a propagated child', ['run-1', 'job'], [attr($spans[0], 'ctxflow.pipeline.id'), attr($spans[0], 'ctxflow.pipeline.name')]);
    $check('pipeline: marks on a local child', ['run-2', 'job2'], [attr($spans[1], 'ctxflow.pipeline.id'), attr($spans[1], 'ctxflow.pipeline.name')]);
}

foreach (['attempt', 'inputs'] as $label) {
    ++$run;
    $message = '';
    try {
        $label === 'attempt' ? Pipeline::start('run-1', attempt: 2) : Pipeline::start('run-1', inputs: ['a']);
    } catch (InvalidArgumentException $e) {
        $message = $e->getMessage();
    }
    $check("pipeline: $label needs a step", 'inputs and attempt need a step', $message);
}

++$run;
$message = '';
try {
    \Ctxflow\Otel\conversation(static function (): void {
        throw new RuntimeException('boom');
    }, 'conv-1');
} catch (RuntimeException $e) {
    $message = $e->getMessage();
}
$check('conversation: an exception propagates unchanged', 'boom', $message);

++$run;
$seen = ['x' => 'x'];
$spans = recorded(static function () use (&$seen) {
    \Ctxflow\Otel\conversation(static function () use (&$seen): void {
        \Ctxflow\Otel\pipeline(static function () use (&$seen): void {
            $seen = currentBaggage();
            \Ctxflow\Otel\agentTurn(static function (): void {}, 'bot');
        }, 'run-1');
    }, 'conv-1', 'u1');
});
$check('default: nothing in the baggage', [], $seen);
$check('default: end user and pipeline on the local span', ['u1', 'run-1'], isset($spans[0]) ? [attr($spans[0], 'ctxflow.end_user.id'), attr($spans[0], 'ctxflow.pipeline.id')] : []);

++$run;
$seen = [];
\Ctxflow\Otel\conversation(static function () use (&$seen): void {
    $seen = currentBaggage();
}, 'conv-1', 'u1', 'T', true);
$check('conversation: propagate puts the id and the end user in the baggage, not the title', ['ctxflow.conversation.id' => 'conv-1', 'ctxflow.end_user.id' => 'u1'], $seen);

foreach (['conversation', 'pipeline'] as $kind) {
    ++$run;
    $fail = static function (): void {
        throw new RuntimeException('boom');
    };
    $thrown = 0;
    $spans = recorded(static function ($tracer) use ($kind, $fail, &$thrown) {
        $request = $tracer->spanBuilder('request')->startSpan();
        $scope = $request->activate();
        try {
            $kind === 'conversation' ? \Ctxflow\Otel\conversation($fail, 'conv-1') : \Ctxflow\Otel\pipeline($fail, 'run-1', 'crm-sync');
        } catch (RuntimeException) {
            ++$thrown;
        }
        $scope->detach();
        $request->end();
        try {
            $kind === 'conversation' ? \Ctxflow\Otel\conversation($fail, 'conv-1') : \Ctxflow\Otel\pipeline($fail, 'run-1', 'crm-sync');
        } catch (RuntimeException) {
            ++$thrown;
        }
    });
    $check("$kind: the exception propagates", 2, $thrown);
    $check("$kind: no span was opened", 1, count($spans));
    if (count($spans) === 1) {
        $check("$kind: ERROR on the active span", \OpenTelemetry\API\Trace\StatusCode::STATUS_ERROR, $spans[0]->getStatus()->getCode());
        $check("$kind: one exception event", ['exception'], array_map(static fn($e) => $e->getName(), $spans[0]->getEvents()));
        $markKey = $kind === 'conversation' ? 'ctxflow.conversation.id' : 'ctxflow.pipeline.id';
        $events = $spans[0]->getEvents();
        $check("$kind: the mark is on the exception event", $kind === 'conversation' ? 'conv-1' : 'run-1', $events[0]->getAttributes()->get($markKey));
        if ($kind === 'pipeline') {
            $check('pipeline: the name is on the exception event', 'crm-sync', $events[0]->getAttributes()->get('ctxflow.pipeline.name'));
        }
        $check("$kind: the span carries the same mark", $kind === 'conversation' ? 'conv-1' : 'run-1', $spans[0]->getAttributes()->get($markKey));
    }
}

foreach ([[false, false], [true, true], [false, true], [true, false]] as [$outerPropagates, $innerPropagates]) {
    ++$run;
    $sameBaggage = $otherBaggage = [];
    $spans = recorded(static function () use ($outerPropagates, $innerPropagates, &$sameBaggage, &$otherBaggage) {
        \Ctxflow\Otel\conversation(static function () use ($innerPropagates, &$sameBaggage, &$otherBaggage): void {
            \Ctxflow\Otel\conversation(static function () use (&$sameBaggage): void {
                $sameBaggage = currentBaggage();
                \Ctxflow\Otel\agentTurn(static function (): void {}, 'same');
            }, 'c1', propagate: $innerPropagates);
            \Ctxflow\Otel\conversation(static function () use (&$otherBaggage): void {
                $otherBaggage = currentBaggage();
                \Ctxflow\Otel\agentTurn(static function (): void {}, 'other');
            }, 'c2', propagate: $innerPropagates);
        }, 'c1', 'u1', 'T', $outerPropagates);
    });
    $label = 'conversation reopen: outer ' . json_encode($outerPropagates) . ', inner ' . json_encode($innerPropagates);
    $check("$label (spans)", 2, count($spans));
    if (count($spans) === 2) {
        [$same, $other] = $spans;
        $check("$label: same id keeps user and title", ['u1', 'T'], [attr($same, 'ctxflow.end_user.id'), attr($same, 'ctxflow.conversation.title')]);
        $check("$label: another id keeps nothing", ['c2', null, null], [attr($other, 'ctxflow.conversation.id'), attr($other, 'ctxflow.end_user.id'), attr($other, 'ctxflow.conversation.title')]);
    }
    $check("$label: baggage of another id", $innerPropagates ? ['ctxflow.conversation.id' => 'c2'] : [], $otherBaggage);
    $check("$label: baggage of the same id", $innerPropagates ? ['ctxflow.conversation.id' => 'c1', 'ctxflow.end_user.id' => 'u1'] : [], $sameBaggage);
}

++$run;
$builder = Baggage::getEmpty()->toBuilder();
$builder->set('ctxflow.conversation.id', 'c1');
$builder->set('ctxflow.end_user.id', 'u1');
$incoming = $builder->build()->storeInContext(Context::getCurrent())->activate();
$spans = recorded(static function () {
    \Ctxflow\Otel\conversation(static function (): void {
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'same');
    }, 'c1');
    \Ctxflow\Otel\conversation(static function (): void {
        \Ctxflow\Otel\agentTurn(static function (): void {}, 'other');
    }, 'c2');
});
$incoming->detach();
$check('conversation reopen: from the incoming baggage', ['u1', null], count($spans) === 2 ? [attr($spans[0], 'ctxflow.end_user.id'), attr($spans[1], 'ctxflow.end_user.id')] : []);

++$run;
$spans = recorded(static function () {
    \Ctxflow\Otel\conversation(static function (): void {
        $builder = Baggage::getEmpty()->toBuilder();
        $builder->set('ctxflow.conversation.id', 'c1');
        $builder->set('ctxflow.end_user.id', 'u1');
        $scope = $builder->build()->storeInContext(Context::getCurrent())->activate();
        try {
            \Ctxflow\Otel\agentTurn(static function (): void {}, 't');
        } finally {
            $scope->detach();
        }
    }, 'c2');
});
$check('conversation: a local mark replaces the baggage conversation as a whole', ['c2', null], count($spans) === 1 ? [attr($spans[0], 'ctxflow.conversation.id'), attr($spans[0], 'ctxflow.end_user.id')] : []);

$check('baggage is restored after the scope', 0, iterator_count(Baggage::getCurrent()->getAll()));

echo $failures === [] ? "ok: $run vector cases\n" : implode("\n", $failures) . "\n" . count($failures) . " failed of $run\n";
exit($failures === [] ? 0 : 1);
