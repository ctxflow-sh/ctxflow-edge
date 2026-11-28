<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Closure;
use Generator;
use Illuminate\Http\Client\RequestException;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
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
use Throwable;

/**
 * A Prism provider that gives every text and structured call of the provider it wraps a GenAI span.
 * Everything else (embeddings, images, audio, moderation, streams and the extra methods of a provider)
 * passes through untouched. A failure of the instrumentation is logged once and the call goes on;
 * an exception of the wrapped provider is recorded and rethrown as it is.
 *
 * A call is one span, also when the provider loops over tool calls inside it: the usage is the sum of
 * its steps, and the tool code runs inside the span, so its own spans nest under it.
 *
 * @internal
 */
final class TracedProvider extends Provider
{
    public const SCOPE_NAME = 'ctxflow.instrumentation.prism';

    public function __construct(private readonly Provider $inner) {}

    public function text(TextRequest $request): TextResponse
    {
        return $this->traced(
            fn() => PrismGenAi::requestAttributes($request->provider(), $request->model(), $request->systemPrompts(), $request->messages()),
            $request->model(),
            fn(): TextResponse => $this->inner->text($request),
        );
    }

    public function structured(StructuredRequest $request): StructuredResponse
    {
        return $this->traced(
            fn() => PrismGenAi::requestAttributes($request->provider(), $request->model(), $request->systemPrompts(), $request->messages()),
            $request->model(),
            fn(): StructuredResponse => $this->inner->structured($request),
        );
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

    /**
     * @template R of TextResponse|StructuredResponse
     * @param Closure(): array<non-empty-string, bool|int|string|list<string>> $requestAttributes
     * @param Closure(): R $call
     * @return R
     */
    private function traced(Closure $requestAttributes, string $model, Closure $call): TextResponse|StructuredResponse
    {
        $span = Guard::run(fn() => Globals::tracerProvider()->getTracer(self::SCOPE_NAME)
            ->spanBuilder('chat ' . ($model === '' ? 'unknown' : $model))
            ->setSpanKind(SpanKind::KIND_CLIENT)
            ->setAttributes($requestAttributes())
            ->startSpan());
        if ($span === null) {
            return $call();
        }
        $scope = Guard::run($span->activate(...));
        try {
            $response = $call();
            Guard::run(fn() => $span->setAttributes(PrismGenAi::responseAttributes($response)));

            return $response;
        } catch (Throwable $e) {
            Guard::run(function () use ($span, $e): void {
                [$type, $message] = PrismGenAi::error($e);
                $span->setAttribute('error.type', $type);
                if (!$e instanceof RequestException) { // an HTTP error is the provider's answer: type and status say it all
                    $span->recordException($e);
                }
                $span->setStatus(StatusCode::STATUS_ERROR, $message);
            });
            throw $e;
        } finally {
            if ($scope !== null) {
                Guard::run($scope->detach(...));
            }
            Guard::run($span->end(...));
        }
    }
}
