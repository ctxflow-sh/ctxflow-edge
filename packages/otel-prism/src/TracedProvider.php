<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Closure;
use Generator;
use Illuminate\Http\Client\RequestException;
use OpenTelemetry\API\Common\Time\Clock;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use Prism\Prism\Contracts\Message;
use Prism\Prism\Audio\AudioResponse as TextToSpeechResponse;
use Prism\Prism\Audio\SpeechToTextRequest;
use Prism\Prism\Audio\TextResponse as SpeechToTextResponse;
use Prism\Prism\Audio\TextToSpeechRequest;
use Prism\Prism\Embeddings\Request as EmbeddingsRequest;
use Prism\Prism\Embeddings\Response as EmbeddingsResponse;
use Prism\Prism\Images\Request as ImagesRequest;
use Prism\Prism\Images\Response as ImagesResponse;
use Prism\Prism\Moderation\Request as ModerationRequest;
use Prism\Prism\Moderation\Response as ModerationResponse;
use Prism\Prism\Providers\Provider;
use Prism\Prism\Streaming\Events\StreamEvent;
use Prism\Prism\Structured\Request as StructuredRequest;
use Prism\Prism\Structured\Response as StructuredResponse;
use Prism\Prism\Text\Request as TextRequest;
use Prism\Prism\Text\Response as TextResponse;
use Prism\Prism\Tool;
use Prism\Prism\ValueObjects\Messages\SystemMessage;
use ReflectionProperty;
use Throwable;

/**
 * A Prism provider that gives every text and structured call of the provider it wraps GenAI spans.
 * Everything else (embeddings, images, audio, moderation, streams, and the properties and extra methods
 * of a provider) passes through untouched. A failure of the instrumentation is logged once and the call
 * goes on; an exception of the wrapped provider is recorded and rethrown as it is.
 *
 * One span per LLM call: Prism runs the tool loop inside one `text()` call, and `Response::$steps` has
 * one entry per LLM call, so a call with N steps leaves N sibling `chat` spans (see `traced()`).
 *
 * `instanceof <ConcreteProvider>` and `method_exists()` for the extras of a provider see this decorator,
 * not the provider; use the forwarded property or method instead.
 *
 * @internal
 */
final class TracedProvider extends Provider
{
    public const SCOPE_NAME = 'ctxflow.instrumentation.prism';

    public function __construct(private readonly Provider $inner) {}

    public function text(TextRequest $request): TextResponse
    {
        return $this->traced($request, fn(): TextResponse => $this->inner->text($request));
    }

    public function structured(StructuredRequest $request): StructuredResponse
    {
        return $this->traced($request, fn(): StructuredResponse => $this->inner->structured($request));
    }

    public function embeddings(EmbeddingsRequest $request): EmbeddingsResponse
    {
        return $this->inner->embeddings($request);
    }

    public function images(ImagesRequest $request): ImagesResponse
    {
        return $this->inner->images($request);
    }

    public function moderation(ModerationRequest $request): ModerationResponse
    {
        return $this->inner->moderation($request);
    }

    public function textToSpeech(TextToSpeechRequest $request): TextToSpeechResponse
    {
        return $this->inner->textToSpeech($request);
    }

    public function speechToText(SpeechToTextRequest $request): SpeechToTextResponse
    {
        return $this->inner->speechToText($request);
    }

    /** @return Generator<StreamEvent> streamed calls are not traced */
    public function stream(TextRequest $request): Generator
    {
        return $this->inner->stream($request);
    }

    public function handleRequestException(string $model, RequestException $e): never
    {
        $this->inner->handleRequestException($model, $e);
    }

    /**
     * The extra methods of a provider (for example Mistral `ocr()`).
     *
     * @param array<mixed> $arguments
     */
    public function __call(string $method, array $arguments): mixed
    {
        return $this->inner->{$method}(...$arguments);
    }

    /** The public properties of a provider (for example `OpenAI::$url`). */
    public function __get(string $name): mixed
    {
        return $this->inner->{$name};
    }

    public function __isset(string $name): bool
    {
        return isset($this->inner->{$name});
    }

    /**
     * Run the call, then make the spans of what happened.
     *
     * Prism gives no hook per LLM call and no timing per step, and it runs the tool code inside the call.
     * So the tools of the request are wrapped for the call (`ToolRecorder`): each tool run is an
     * `execute_tool` span with its real start and end, a child of the current span, current while the tool
     * runs (what the tool traces nests under it). No `chat` span is active while the call runs. Once the
     * call is over there is one `chat` span per entry of `steps` (a CLIENT span of that LLM call: own model,
     * response id, tokens, input and output messages, finish reason), all children of the current span, and
     * the tool spans get the id of the tool call they match. Prism gives no time per step: when every step
     * but the last ran tools, a step ends where its first tool started and the next one starts where its
     * last tool ended; otherwise the wall time of the call is split equally between the steps. A call that
     * throws leaves one `chat` span with the error (the steps of a failed call are lost with it), so the
     * usage of steps that had already succeeded is not reported. Concurrent tools get no span.
     *
     * @template R of TextResponse|StructuredResponse
     * @param TextRequest|StructuredRequest $request
     * @param Closure(): R $call
     * @return R
     */
    private function traced(TextRequest|StructuredRequest $request, Closure $call): TextResponse|StructuredResponse
    {
        $clock = Clock::getDefault();
        $start = Guard::run($clock->now(...));
        $input = [$request->provider(), $request->model(), $request->systemPrompts(), $request->messages()];
        $recorder = new ToolRecorder();
        $tools = array_values($request->tools());
        if ($tools !== []) {
            Guard::run(fn() => self::setTools($request, $recorder->wrap($tools)));
        }
        try {
            $response = $call();
        } catch (Throwable $e) {
            Guard::run(fn() => $recorder->settle([]));
            Guard::run(fn() => $this->failed($input, $e, $start ?? $clock->now(), $clock->now()));
            throw $e;
        } finally {
            if ($tools !== []) {
                Guard::run(fn() => self::setTools($request, $tools));
            }
        }
        $end = $clock->now();
        $bounds = Guard::run(fn(): array => $recorder->settle(array_values($response->steps->values()->all()))) ?? [];
        Guard::run(fn() => $this->steps($input, $response, $start ?? $end, $end, $bounds));

        return $response;
    }

    /**
     * Prism has no setter for the tools of a request.
     *
     * @param array<int, Tool> $tools
     */
    private static function setTools(TextRequest|StructuredRequest $request, array $tools): void
    {
        // No public setter in prism 0.103 and 0.104: if Prism changes the property only the tool spans are lost (Guard), and the tier-2 scenario detects it.
        (new ReflectionProperty($request, 'tools'))->setValue($request, $tools);
    }

    /**
     * @param array{string, string, array<SystemMessage>, array<Message>} $input
     * @param array<int, array{int, int}> $bounds the span of the tool runs of each step, by step index
     */
    private function steps(array $input, TextResponse|StructuredResponse $response, int $start, int $end, array $bounds): void
    {
        [$provider, $model] = $input;
        $steps = array_values($response->steps->values()->all());
        if ($steps === []) { // not expected: Prism always has a step; the call is then one span from its totals
            $this->span($model, [...PrismGenAi::requestAttributes($provider, $model, $input[2], $input[3]), ...PrismGenAi::responseAttributes($response, $provider)], $start)->end($end);

            return;
        }
        $windows = self::windows(count($steps), $start, $end, $bounds);
        foreach ($steps as $i => $step) {
            $this->span($model, [...PrismGenAi::requestAttributes($provider, $model, $step->systemPrompts, PrismGenAi::inputMessages($step)), ...PrismGenAi::responseAttributes($step, $provider)], $windows[$i][0])->end($windows[$i][1]);
        }
    }

    /**
     * The `[from, to]` time of each step: from the tool runs when each step but the last has one and they
     * are in order (a step ends where its first tool started and the next starts where its last tool
     * ended), else the wall time split equally.
     *
     * @param array<int, array{int, int}> $bounds
     * @return list<array{int, int}>
     */
    private static function windows(int $count, int $start, int $end, array $bounds): array
    {
        $windows = [];
        $from = $start;
        for ($i = 0; $i < $count - 1; $i++) {
            if (!isset($bounds[$i]) || $bounds[$i][0] < $from || $bounds[$i][1] < $bounds[$i][0] || $bounds[$i][1] > $end) {
                return array_map(static fn(int $i): array => [$start + intdiv(($end - $start) * $i, $count), $start + intdiv(($end - $start) * ($i + 1), $count)], range(0, $count - 1));
            }
            $windows[] = [$from, $bounds[$i][0]];
            $from = $bounds[$i][1];
        }
        $windows[] = [$from, $end];

        return $windows;
    }

    /**
     * @param array{string, string, array<SystemMessage>, array<Message>} $input
     */
    private function failed(array $input, Throwable $e, int $start, int $end): void
    {
        $span = $this->span($input[1], PrismGenAi::requestAttributes(...$input), $start);
        [$type, $message] = PrismGenAi::error($e);
        $span->setAttribute('error.type', $type);
        if (!$e instanceof RequestException) { // an HTTP error is the provider's answer: type and status say it all
            $span->recordException($e);
        }
        $span->setStatus(StatusCode::STATUS_ERROR, $message);
        $span->end($end);
    }

    /**
     * A started `chat <model>` CLIENT span, a child of the current span and not made current.
     *
     * @param array<non-empty-string, bool|int|string|list<string>> $attributes
     */
    private function span(string $model, array $attributes, int $start): SpanInterface
    {
        return Globals::tracerProvider()->getTracer(self::SCOPE_NAME)
            ->spanBuilder('chat ' . ($model === '' ? 'unknown' : $model))
            ->setSpanKind(SpanKind::KIND_CLIENT)
            ->setStartTimestamp($start)
            ->setAttributes($attributes)
            ->startSpan();
    }
}
