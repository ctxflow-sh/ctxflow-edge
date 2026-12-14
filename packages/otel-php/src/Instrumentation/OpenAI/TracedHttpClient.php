<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

use Closure;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanInterface;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;
use OpenTelemetry\Context\ScopeInterface;
use Psr\Http\Client\ClientInterface;
use Psr\Http\Message\RequestInterface;
use Psr\Http\Message\ResponseInterface;
use Psr\Http\Message\StreamInterface;
use Throwable;

/**
 * A PSR-18 client that gives every chat and embeddings call of a provider API a GenAI span (by default the
 * OpenAI chat completions, Responses and embeddings APIs; another provider is a `GenAiDialect`).
 * Anything else passes through untouched. A streamed OpenAI call (`"stream": true`) has the same span: it
 * ends when the app has read the stream to its end, closed it, or the read failed, and its attributes
 * come from the SSE events as they pass (the app gets the bytes as they come, nothing is held back). A
 * streamed call of a dialect that cannot read its stream (Anthropic, Ollama) passes through untouched.
 * A failure of the instrumentation is logged once and the call goes on; an exception of the inner
 * client is recorded and rethrown as it is.
 */
final class TracedHttpClient implements ClientInterface
{
    use LogsMessagesTrait;

    public const SCOPE_NAME = 'ctxflow.instrumentation.openai-php';

    /** @var array<string, true> */
    private static array $warned = [];

    /** The most of an error body of a streamed call that is kept to read the error code from. */
    private const ERROR_BODY_LIMIT = 65536;

    public function __construct(
        private readonly ClientInterface $inner,
        private readonly GenAiDialect $dialect = new OpenAiDialect(),
        private readonly string $scopeName = self::SCOPE_NAME,
    ) {}

    public function sendRequest(RequestInterface $request): ResponseInterface
    {
        return $this->trace($request, fn(RequestInterface $r): ResponseInterface => $this->inner->sendRequest($r));
    }

    /**
     * Send `$request` with `$send` (the inner client, or a variant of it, such as Guzzle with `stream`) inside the span of the call.
     *
     * @param Closure(RequestInterface): ResponseInterface $send
     */
    public function trace(RequestInterface $request, Closure $send): ResponseInterface
    {
        $call = $this->guard(fn(): ?array => $this->start($request));
        if ($call === null) {
            return $send($request);
        }
        [$span, $scope, $api, $streamed] = $call;
        $ended = false;
        try {
            $response = $send($request);
            if ($streamed) {
                $watched = $this->guard(fn(): ResponseInterface => $this->watch($span, $api, $response));
                $ended = $watched !== null; // the span ends when the stream does
                $response = $watched ?? $response;
            } else {
                $this->guard(fn() => $this->finish($span, $api, $response));
            }

            return $response;
        } catch (Throwable $e) {
            $this->guard(fn() => $this->fail($span, $e));
            throw $e;
        } finally {
            $this->guard($scope->detach(...));
            if (!$ended) {
                $this->guard($span->end(...));
            }
        }
    }

    /** @return array{SpanInterface, ScopeInterface, string, bool}|null null: not a traced call */
    private function start(RequestInterface $request): ?array
    {
        $api = $request->getMethod() === 'POST' ? $this->dialect->apiOf($request->getUri()->getPath()) : null;
        $text = $api === null ? null : $this->bodyText($request->getBody(), 'request');
        $body = $text === null ? null : Json::decode($text);
        if ($api === null || $body === null || $this->dialect->isStreamed($api, $body)) {
            return null;
        }
        $attributes = $this->dialect->requestAttributes($api, $body, $request->getUri()->getHost());
        $model = Json::str($body['model'] ?? null) ?? 'unknown';
        $span = Globals::tracerProvider()->getTracer($this->scopeName)
            ->spanBuilder($this->dialect->operationOf($api) . " $model")
            ->setSpanKind(SpanKind::KIND_CLIENT)
            ->setAttributes($attributes)
            ->startSpan();

        return [$span, $span->activate(), $api, ($body['stream'] ?? false) === true];
    }

    private function finish(SpanInterface $span, string $api, ResponseInterface $response): void
    {
        $text = $this->bodyText($response->getBody(), 'response');
        $status = $response->getStatusCode();
        if ($status >= 200 && $status < 300) {
            $body = $text === null ? null : Json::decode($text);
            if ($body !== null) {
                $span->setAttributes($this->dialect->responseAttributes($api, $body));
            }

            return;
        }
        $this->failStatus($span, $response, $text);
    }

    /** Give the response a body that reports the stream to the span as the app reads it, and ends the span with it. */
    private function watch(SpanInterface $span, string $api, ResponseInterface $response): ResponseInterface
    {
        $status = $response->getStatusCode();
        $stream = new StreamedGenAi($api);
        $raw = '';
        $ok = $status >= 200 && $status < 300;
        $onData = $ok
            ? fn(string $chunk): bool => $this->guard(fn(): bool => $stream->feed($chunk)) ?? false
            : function (string $chunk) use (&$raw): bool {
                $raw = strlen($raw) < self::ERROR_BODY_LIMIT ? $raw . $chunk : $raw;

                return false;
            };
        $onEnd = function (?Throwable $error) use ($span, $stream, $response, $ok, &$raw): void {
            $this->guard(function () use ($span, $stream, $response, $ok, $error, &$raw): void {
                if ($error !== null) {
                    $this->fail($span, $error);
                } elseif (!$ok) {
                    $this->failStatus($span, $response, $raw);
                } else {
                    $span->setAttributes($stream->attributes());
                    $failure = $stream->error();
                    if ($failure !== null) {
                        $span->setAttribute('error.type', $failure[0]);
                        $span->setStatus(StatusCode::STATUS_ERROR, $failure[1]);
                    }
                }
            });
            $this->guard($span->end(...));
        };

        return $response->withBody(new TracedStream($response->getBody(), $onData, $onEnd));
    }

    /** Mark the span failed by the HTTP status, with the provider error of the body (`$text`) when it has one. */
    private function failStatus(SpanInterface $span, ResponseInterface $response, ?string $text): void
    {
        // Guzzle's PSR-18 `sendRequest()` forces `http_errors` off, so a 4xx/5xx comes back as a response, not as an exception (a 3xx the client did not follow is no answer either: the libraries treat every non-2xx as a failure): the provider error code (else its type, else the HTTP status) is the error type.
        $span->setAttribute('error.type', $this->dialect->errorCode($text ?? '') ?? (string) $response->getStatusCode());
        $span->setStatus(StatusCode::STATUS_ERROR, $this->dialect->errorMessage($text ?? '') ?? $response->getReasonPhrase());
    }

    private function fail(SpanInterface $span, Throwable $e): void
    {
        $span->setAttribute('error.type', $e::class);
        $span->recordException($e);
        $span->setStatus(StatusCode::STATUS_ERROR, $e->getMessage());
    }

    /** The body as text, leaving the stream where it was; null (and one warning) when it cannot be rewound. */
    private function bodyText(StreamInterface $body, string $what): ?string
    {
        if (!$body->isSeekable()) {
            $this->warnOnce($what, "a $what body is not seekable, so the span has no content or token usage (or no span for a request)");

            return null;
        }
        $position = $body->tell();
        $text = (string) $body;
        $body->seek($position);

        return $text;
    }

    private function warnOnce(string $key, string $message): void
    {
        if (!isset(self::$warned[$key])) {
            self::$warned[$key] = true;
            self::logWarning('ctxflow openai-php instrumentation: ' . $message);
        }
    }

    /**
     * Run instrumentation code so that it never breaks the call: log once and return null.
     *
     * @template T
     * @param callable(): T $block
     * @return T|null
     */
    private function guard(callable $block): mixed
    {
        try {
            return $block();
        } catch (Throwable $e) {
            $this->warnOnce('failed', 'failed, the call goes on without a span: ' . $e->getMessage());

            return null;
        }
    }
}
