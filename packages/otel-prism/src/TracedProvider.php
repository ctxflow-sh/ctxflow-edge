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
use Prism\Prism\ValueObjects\Messages\SystemMessage;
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
     * Prism gives no hook per LLM call and no timing per step, and it runs the tool code inside the
     * call. So no span is active while the call runs (the tool code, and what it traces, stays a sibling
     * under the current span, for example `invoke_agent`; a CLIENT span is never its parent), and once the
     * call is over there is one `chat` span per entry of `steps` (a CLIENT span of that LLM call: own
     * model, response id, tokens, input and output messages, finish reason), all children of the current
     * span. The wall time of the call is split equally between the steps, in order, as Prism does not
     * say more. A call that throws leaves one `chat` span with the error (the steps of a failed call are
     * lost with it), so the usage of steps that had already succeeded is not reported.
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
        try {
            $response = $call();
        } catch (Throwable $e) {
            Guard::run(fn() => $this->failed($input, $e, $start ?? $clock->now(), $clock->now()));
            throw $e;
        }
        Guard::run(fn() => $this->steps($input, $response, $start ?? $clock->now(), $clock->now()));

        return $response;
    }

    /**
     * @param array{string, string, array<SystemMessage>, array<Message>} $input
     */
    private function steps(array $input, TextResponse|StructuredResponse $response, int $start, int $end): void
    {
        [$provider, $model] = $input;
        $steps = $response->steps->values()->all();
        if ($steps === []) { // not expected: Prism always has a step; the call is then one span from its totals
            $this->span($model, [...PrismGenAi::requestAttributes($provider, $model, $input[2], $input[3]), ...PrismGenAi::responseAttributes($response)], $start)->end($end);

            return;
        }
        $count = count($steps);
        foreach ($steps as $i => $step) {
            $from = $start + intdiv(($end - $start) * $i, $count);
            $to = $start + intdiv(($end - $start) * ($i + 1), $count);
            $this->span($model, [...PrismGenAi::requestAttributes($provider, $model, $step->systemPrompts, PrismGenAi::inputMessages($step)), ...PrismGenAi::responseAttributes($step)], $from)->end($to);
        }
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
