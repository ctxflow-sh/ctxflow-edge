<?php

declare(strict_types=1);

/**
 * PHP driver of the `prompt()` conformance: `php prompt_run.php <script.json>`.
 *
 * The format of the script and of the output is in `conformance/prompt_harness.py`. Needs
 * `composer install` in `packages/otel-php`. PHP text is bytes: a lone surrogate of the script is
 * given to the SDK as its three bytes `ED xx xx`. There is no concurrency: `defer` keeps the
 * context of its point and runs its steps under it at `resume`.
 */

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Prompt;
use Ctxflow\Otel\PromptCache;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\API\Baggage\Entry;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\LoggerHolder;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ContextInterface;
use Psr\Log\AbstractLogger;

use function Ctxflow\Otel\conversation;

require __DIR__ . '/../../../packages/otel-php/vendor/autoload.php';

const WAIT_S = 5.0;
const SETTLE_US = 300_000;

/** The error of the `raise` step. */
final class ApplicationError extends Exception {}

/** Every log record as text, and the warnings of the SDK apart. */
final class Records extends AbstractLogger
{
    /** @var list<string> */
    public array $text = [];

    /** @var list<string> */
    public array $warnings = [];

    /**
     * Untyped parameters: valid for psr/log 1 and 3.
     *
     * @param mixed $level
     * @param mixed $message
     * @param array<mixed> $context
     */
    public function log($level, $message, array $context = []): void
    {
        $level = is_string($level) ? $level : '';
        $message = is_string($message) || $message instanceof Stringable ? (string) $message : '';
        $line = "$level $message " . json_encode($context, JSON_INVALID_UTF8_SUBSTITUTE | JSON_PARTIAL_OUTPUT_ON_ERROR);
        $this->text[] = $line;
        if ($level === 'warning' && str_contains($message, 'ctxflow')) {
            $this->warnings[] = $line;
        }
    }
}

/** What the steps share. */
final class Run
{
    /** @var list<array<string, mixed>> */
    public array $results = [];

    /** @var array<string, Prompt> */
    public array $opened = [];

    /** @var array<string, ContextInterface> */
    public array $captured = [];

    /** @var list<array{ContextInterface, array<mixed>}> */
    public array $deferred = [];

    public float $offset = 0.0;

    public function __construct(public readonly string $control) {}
}

/** @return array<mixed> */
function scriptArray(mixed $value): array
{
    return is_array($value) ? $value : throw new LogicException('script: expected an object or list');
}

function scriptText(mixed $value): string
{
    return is_string($value) ? $value : throw new LogicException('script: expected a string');
}

/** The script, with each lone surrogate escape as its three bytes. */
function readScript(string $path): mixed
{
    $json = (string) file_get_contents($path);
    // `json_decode` refuses a lone surrogate: a mark takes its place, pairs stay as they are.
    $marked = preg_replace_callback(
        '/(?<!\\\\)((?:\\\\\\\\)*)(\\\\ud[89ab][0-9a-f]{2}\\\\ud[c-f][0-9a-f]{2})|(?<!\\\\)((?:\\\\\\\\)*)\\\\u(d[89a-f][0-9a-f]{2})/i',
        static fn(array $m): string => isset($m[4]) ? $m[3] . '<surrogate:' . $m[4] . '>' : $m[0],
        $json,
    );
    $script = json_decode((string) $marked, true, 512, JSON_THROW_ON_ERROR);
    $script = scriptArray($script);
    array_walk_recursive($script, static function (mixed &$value): void {
        if (is_string($value)) {
            $value = preg_replace_callback('/<surrogate:([0-9a-f]{4})>/i', static function (array $m): string {
                $unit = (int) hexdec($m[1]);

                return chr(0xE0 | ($unit >> 12)) . chr(0x80 | (($unit >> 6) & 0x3F)) . chr(0x80 | ($unit & 0x3F));
            }, $value);
        }
    });

    return $script;
}

/** The function under test as a plain callable: a bad argument must reach it as it is. */
function promptFunction(): callable
{
    return 'Ctxflow\Otel\prompt';
}

/** @return array{error: string, message: string} */
function failure(Throwable $error): array
{
    $kind = match (true) {
        $error instanceof TypeError => 'type',
        $error instanceof InvalidArgumentException => 'argument',
        $error instanceof RuntimeException => 'unavailable',
        default => $error::class,
    };

    return ['error' => $kind, 'message' => $error->getMessage()];
}

/** @return array{name: string, version: ?int, text: string} */
function seen(Prompt $prompt): array
{
    return ['name' => $prompt->name, 'version' => $prompt->version, 'text' => $prompt->text];
}

/**
 * A `prompt` step: its result takes its place before the results of its children.
 *
 * @param array<mixed> $step
 */
function runPrompt(Run $run, array $step): void
{
    $slot = count($run->results);
    $run->results[] = [];
    $result = [];
    $args = isset($step['args'])
        ? scriptArray($step['args'])
        : array_intersect_key($step, ['name' => 0, 'key' => 0, 'fallback' => 0]);
    $started = hrtime(true);
    $elapsed = static fn(): float => (hrtime(true) - $started) / 1e6;
    $block = static function (Prompt $prompt) use ($run, $step, $elapsed, &$result): void {
        $result = ['ms' => $elapsed()] + seen($prompt);
        if (isset($step['render'])) {
            $render = [$prompt, 'render'];
            try {
                $result['rendered'] = $render(...scriptArray($step['render']));
            } catch (InvalidArgumentException|TypeError $error) {
                $result += failure($error);
            }
        }
        playSteps($run, scriptArray($step['steps'] ?? []));
    };
    try {
        $prompt = promptFunction();
        $prompt(...['block' => $block] + $args);
    } catch (ApplicationError) {
        $result['raised'] = true;
    } catch (InvalidArgumentException|RuntimeException|TypeError $error) {
        $result += ['ms' => $elapsed()];
        $result = failure($error) + $result;
    }
    array_splice($run->results, $slot, 1, [$result]);
}

/** How many requests the server has had. */
function requestCount(Run $run): int
{
    return (int) file_get_contents($run->control . '/_control/requests');
}

/** @param array<mixed> $step */
function playStep(Run $run, array $step): void
{
    $op = scriptText($step['op']);
    $children = scriptArray($step['steps'] ?? []);
    switch ($op) {
        case 'prompt':
            runPrompt($run, $step);
            break;
        case 'open':
            $prompt = Prompt::start(scriptText($step['name']));
            $run->opened[scriptText($step['id'])] = $prompt;
            $run->results[] = seen($prompt);
            break;
        case 'close':
            $run->opened[scriptText($step['id'])]->end();
            break;
        case 'capture':
            $run->captured[scriptText($step['id'])] = Context::getCurrent();
            break;
        case 'attach':
            under($run, $run->captured[scriptText($step['id'])], $children);
            break;
        case 'defer':
            $run->deferred[] = [Context::getCurrent(), $children];
            break;
        case 'resume':
            foreach ($run->deferred as [$context, $steps]) {
                under($run, $context, $steps);
            }
            $run->deferred = [];
            break;
        case 'advance':
            $seconds = $step['seconds'];
            $run->offset += is_int($seconds) || is_float($seconds) ? $seconds : throw new LogicException('script: seconds');
            break;
        case 'requests':
            $deadline = microtime(true) + WAIT_S;
            while (requestCount($run) < $step['expect'] && microtime(true) < $deadline) {
                usleep(20_000);
            }
            usleep(SETTLE_US);
            $run->results[] = ['count' => requestCount($run)];
            break;
        case 'until':
            $run->results[] = ['version' => until(scriptText($step['name']), scriptArray($step['expect'])['version'])];
            break;
        case 'span':
            $span = Globals::tracerProvider()->getTracer('ctxflow-conformance')->spanBuilder(scriptText($step['name']) ?: 'span')->startSpan();
            $scope = $span->activate();
            try {
                playSteps($run, $children);
            } finally {
                $scope->detach();
                $span->end();
            }
            break;
        case 'conversation':
            conversation(static fn() => playSteps($run, $children), scriptText($step['id']));
            break;
        case 'baggage':
            $builder = Baggage::getCurrent()->toBuilder();
            foreach (scriptArray($step['entries']) as $key => $value) {
                $builder->set((string) $key, scriptText($value));
            }
            under($run, Context::getCurrent()->withContextValue($builder->build()), $children);
            break;
        case 'headers':
            $headers = [];
            Globals::propagator()->inject($headers);
            $baggage = [];
            foreach (Baggage::getCurrent()->getAll() as $key => $entry) {
                $baggage[] = [$key, $entry instanceof Entry ? $entry->getValue() : null];
            }
            $run->results[] = ['headers' => $headers, 'baggage' => $baggage];
            break;
        case 'raise':
            throw new ApplicationError('the application failed');
        default:
            throw new LogicException("unknown step '$op'");
    }
}

/** @param array<mixed> $steps */
function under(Run $run, ContextInterface $context, array $steps): void
{
    $scope = $context->activate();
    try {
        playSteps($run, $steps);
    } finally {
        $scope->detach();
    }
}

/** Run the block again and again until it gives `$version` (at most `WAIT_S`). */
function until(string $name, mixed $version): ?int
{
    $deadline = microtime(true) + WAIT_S;
    do {
        $prompt = Prompt::start($name);
        $prompt->end();
        if ($prompt->version === $version) {
            break;
        }
        usleep(50_000);
    } while (microtime(true) < $deadline);

    return $prompt->version;
}

/** @param array<mixed> $steps */
function playSteps(Run $run, array $steps): void
{
    foreach ($steps as $step) {
        playStep($run, scriptArray($step));
    }
}

$script = scriptArray(readScript($argv[1] ?? ''));
$records = new Records();
LoggerHolder::set($records);
$run = new Run(scriptText($script['control']));
PromptCache::setClock(static fn(): float => microtime(true) + $run->offset);
$provider = Ctxflow::init();
playSteps($run, scriptArray($script['steps']));
$provider->shutdown();
echo json_encode(
    ['results' => $run->results, 'warnings' => $records->warnings, 'log' => implode("\n", $records->text)],
    JSON_THROW_ON_ERROR | JSON_INVALID_UTF8_SUBSTITUTE,
), "\n";
