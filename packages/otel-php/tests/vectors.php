<?php

declare(strict_types=1);

/**
 * Tier 1: runs the language-neutral vectors `config.json`, `identity.json`, `data-read.json`, `data-write.json`, `data-operation.json`, `plain-value.json`, `step.json`, `pipeline-block.json`, `text-hash.json`, `source-hash.json`, `as-id.json`, `chunk-text-hashes.json` and `chunk-id.json` against the SDK.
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
        $actual = ['attributes' => Pipeline::attributes(str($args['name']), $inputs, $outputs, $args['attempt'] ?? null, $args['max_items'] ?? Pipeline::MAX_ITEMS)];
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
foreach (obj(vectors('pipeline-block')['cases']) as $case) {
    $case = obj($case);
    ++$run;
    $args = obj($case['args']);
    $expected = obj($case['expected']);
    $exporter = new InMemoryExporter();
    $provider = new TracerProvider([new SimpleSpanProcessor($exporter)]);
    $scope = Context::getCurrent()->with(ContextKeys::tracerProvider(), $provider)->activate();
    try {
        $attempt = $args['attempt'] ?? null;
        if ($attempt !== null && !is_int($attempt)) {
            // The strict `?int` type of the SDK rejects it (a boolean, text, a decimal or an integer past int64).
            throw new InvalidArgumentException('attempt must be an integer >= 1');
        }
        $running = Pipeline::start(
            str($args['pipeline_id']),
            isset($args['name']) ? str($args['name']) : null,
            isset($args['parent']) ? str($args['parent']) : null,
            null,
            [],
            $attempt,
            ($args['propagate'] ?? true) !== false,
        );
        $entries = [];
        foreach (Baggage::getCurrent()->getAll() as $key => $entry) {
            if ($entry instanceof Entry && is_string($key)) {
                $entries[$key] = $entry->getValue();
            }
        }
        ksort($entries);
        DataWrite::span(static fn(): null => null, 'client.orders', ['1'], ['2']);
        $running->end();
        $spans = $exporter->getSpans();
        $attributesOf = static function (mixed $span): array {
            $attributes = $span instanceof SpanDataInterface ? $span->getAttributes()->toArray() : [];
            ksort($attributes);

            return $attributes;
        };
        $mark = array_filter($attributesOf($spans[0] ?? null), static fn(string $key): bool => str_starts_with($key, 'ctxflow.pipeline.'), ARRAY_FILTER_USE_KEY);
        $actual = ['block' => $attributesOf($spans[1] ?? null), 'child' => $mark, 'baggage' => $entries];
    } catch (InvalidArgumentException $e) {
        $actual = ['error' => argumentOf($e)];
    } finally {
        $scope->detach();
    }
    $check('pipeline block: ' . str($case['name']), $expected, $actual);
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
$check('baggage is restored after the scope', 0, iterator_count(Baggage::getCurrent()->getAll()));

echo $failures === [] ? "ok: $run vector cases\n" : implode("\n", $failures) . "\n" . count($failures) . " failed of $run\n";
exit($failures === [] ? 0 : 1);
