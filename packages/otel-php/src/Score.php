<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Composer\InstalledVersions;
use Ctxflow\Semconv\Semconv;
use GuzzleHttp\Client;
use GuzzleHttp\Exception\TransferException;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\Contrib\Otlp\OtlpUtil;
use OpenTelemetry\API\Signals;
use OpenTelemetry\SDK\Common\Configuration\Configuration;
use OpenTelemetry\SDK\Common\Configuration\Variables;
use OpenTelemetry\SDK\Sdk;
use Psr\Http\Message\ResponseInterface;
use Throwable;

/**
 * Scores of a trace: `score()` sends one to `POST /v1/scores`; `recordEvaluation()` adds one to the active span as
 * the OpenTelemetry `gen_ai.evaluation.result` event.
 *
 * @internal Use the functions of `Ctxflow\Otel`.
 */
final class Score
{
    use LogsMessagesTrait;

    private const TIMEOUT_S = 2.0; // per attempt, in total
    private const CONNECT_TIMEOUT_S = 1.0;
    private const RETRY_DELAY_S = 0.2;
    private const MAX_RETRY_DELAY_S = 1.0; // cap of `Retry-After`
    private const ATTEMPTS = 2;
    private const BODY_LIMIT = 65536;
    private const REASON_LIMIT = 200;
    private const TRACE_ID = '/\A(?!0{32})[0-9a-fA-F]{32}\z/';
    private const SPAN_ID = '/\A(?!0{16})[0-9a-fA-F]{16}\z/';
    private const CODE = '/\A[A-Za-z0-9_.-]{1,64}\z/';

    private function __construct() {}

    /** See `Ctxflow\Otel\currentTraceId()`. */
    public static function currentTraceId(): ?string
    {
        $context = Span::getCurrent()->getContext();

        return $context->isValid() && $context->isSampled() ? $context->getTraceId() : null;
    }

    /** See `Ctxflow\Otel\recordEvaluation()`. */
    public static function recordEvaluation(mixed $name, mixed $value, mixed $explanation): void
    {
        $span = Span::getCurrent();
        if (!$span->isRecording()) {
            ActiveSpan::warnOnce('evaluation:no-span', 'ctxflow: recordEvaluation wrote nothing because there is no recording span');

            return;
        }
        if (!is_string($name) || $name === '' || !(is_int($value) || is_float($value)) || !is_finite($value)) {
            self::logWarning('ctxflow: recordEvaluation needs a name and a finite number; nothing written');

            return;
        }
        $attributes = [
            Semconv::GEN_AI_EVALUATION_NAME => $name,
            Semconv::GEN_AI_EVALUATION_SCORE_VALUE => (float) $value,
        ];
        if (is_string($explanation) && $explanation !== '') {
            $attributes[Semconv::GEN_AI_EVALUATION_EXPLANATION] = $explanation;
        }
        $span->addEvent(Semconv::GEN_AI_EVALUATION_EVENT, $attributes);
    }

    /** See `Ctxflow\Otel\score()`. Never throws. */
    public static function send(
        mixed $traceId,
        mixed $name,
        mixed $value,
        mixed $spanId,
        mixed $itemRef,
        mixed $comment,
        mixed $source,
        mixed $author,
    ): void {
        try {
            if (Sdk::isDisabled()) {
                self::notSent('OTEL_SDK_DISABLED is set');

                return;
            }
            $entry = self::entry($traceId, $name, $value, $spanId, $itemRef, $comment, $source, $author);
            $url = self::url();
            if ($url === null) {
                self::notSent('OTEL_EXPORTER_OTLP_ENDPOINT is not set');

                return;
            }
            $secrets = array_values(array_filter(
                [$entry['text'] ?? '', $entry['comment'] ?? ''],
                static fn(mixed $secret): bool => is_string($secret) && $secret !== '',
            ));
            self::post($url, json_encode(['scores' => [$entry]], JSON_THROW_ON_ERROR), $secrets);
        } catch (InvalidScore $e) {
            self::notSent($e->getMessage());
        } catch (Throwable $e) {
            self::notSent($e::class); // never its message: the HTTP client can put a header value in it
        }
    }

    private static function notSent(string $reason): void
    {
        self::logWarning("ctxflow: score not sent: $reason");
    }

    /**
     * The wire form of one score.
     *
     * @return array<non-empty-string, string|int|float|bool>
     */
    private static function entry(
        mixed $traceId,
        mixed $name,
        mixed $value,
        mixed $spanId,
        mixed $itemRef,
        mixed $comment,
        mixed $source,
        mixed $author,
    ): array {
        if (!is_string($traceId) || preg_match(self::TRACE_ID, $traceId) !== 1) {
            throw new InvalidScore('traceId must be 32 hex characters');
        }
        if (!is_string($name) || $name === '') {
            throw new InvalidScore('name must be non-empty text');
        }
        if ($source !== 'end_user' && $source !== 'api') {
            throw new InvalidScore('source must be end_user or api');
        }
        $entry = ['traceId' => strtolower($traceId), 'field' => $name];
        if (is_bool($value)) {
            $entry['like'] = $value;
        } elseif ((is_int($value) || is_float($value)) && $value >= 0 && $value <= 1) {
            $entry['number'] = $value;
        } elseif (is_string($value)) {
            $entry['text'] = $value;
        } else {
            throw new InvalidScore('value must be a number from 0 to 1, a boolean or text');
        }
        if ($spanId !== null && $spanId !== '') {
            if (!is_string($spanId) || preg_match(self::SPAN_ID, $spanId) !== 1) {
                throw new InvalidScore('spanId must be 16 hex characters');
            }
            $entry['spanId'] = strtolower($spanId);
        }
        foreach (['itemRef' => $itemRef, 'comment' => $comment, 'author' => $author] as $key => $optional) {
            if ($optional === null || $optional === '') {
                continue;
            }
            if (!is_string($optional)) {
                throw new InvalidScore("$key must be text");
            }
            $entry[$key] = $optional;
        }
        if (isset($entry['itemRef']) && !isset($entry['spanId'])) {
            throw new InvalidScore('itemRef needs spanId');
        }
        $entry['source'] = $source;

        return $entry;
    }

    private static function setting(string $name): string
    {
        return Configuration::has($name) ? Text::trim(Configuration::getString($name)) : '';
    }

    /** The scores URL, from the endpoint of the trace exporter; null if none is set. */
    private static function url(): ?string
    {
        $specific = self::setting(Variables::OTEL_EXPORTER_OTLP_TRACES_ENDPOINT);
        $base = self::setting(Variables::OTEL_EXPORTER_OTLP_ENDPOINT);
        if ($specific === '' && $base === '') {
            return null;
        }
        $parts = parse_url($specific === '' ? $base : $specific);
        $scheme = strtolower($parts['scheme'] ?? '');
        $host = $parts['host'] ?? '';
        if (!in_array($scheme, ['http', 'https'], true) || $host === '') {
            throw new InvalidScore('the exporter endpoint is not an http(s) URL');
        }
        $path = $parts['path'] ?? '';
        $path = str_ends_with($path, '/') ? substr($path, 0, -1) : $path;
        if ($specific !== '') {
            $path = str_ends_with($path, '/v1/traces') ? substr($path, 0, -strlen('/v1/traces')) : '';
        }
        $port = isset($parts['port']) ? ':' . $parts['port'] : '';

        return "$scheme://$host$port$path/v1/scores";
    }

    /**
     * The headers and TLS files of the trace exporter, as request options of Guzzle.
     *
     * @return array<string, mixed>
     */
    private static function options(): array
    {
        $headers = [];
        foreach (OtlpUtil::getHeaders(Signals::TRACE) as $key => $header) {
            $headers[strtolower((string) $key)] = $header;
        }
        $version = InstalledVersions::isInstalled(Ctxflow::DISTRO_NAME)
            ? InstalledVersions::getPrettyVersion(Ctxflow::DISTRO_NAME)
            : null;
        $headers['user-agent'] = 'ctxflow-otel-php/' . ($version ?? 'unknown');
        $headers['content-type'] = 'application/json';
        $options = [
            'headers' => $headers,
            'timeout' => self::TIMEOUT_S,
            'connect_timeout' => self::CONNECT_TIMEOUT_S,
            'allow_redirects' => false, // the key must not reach another host
            'http_errors' => false,
        ];
        foreach (['verify' => 'CERTIFICATE', 'cert' => 'CLIENT_CERTIFICATE', 'ssl_key' => 'CLIENT_KEY'] as $option => $suffix) {
            $path = self::setting("OTEL_EXPORTER_OTLP_TRACES_$suffix") ?: self::setting("OTEL_EXPORTER_OTLP_$suffix");
            if ($path !== '') {
                $options[$option] = $path;
            }
        }

        return $options;
    }

    /**
     * POST `$body`, with one retry on a 503 or a connection fault.
     *
     * @param list<string> $secrets
     */
    private static function post(string $url, string $body, array $secrets): void
    {
        $client = new Client();
        $options = self::options() + ['body' => $body];
        $failure = '';
        for ($attempt = 1; $attempt <= self::ATTEMPTS; $attempt++) {
            $delay = self::RETRY_DELAY_S;
            $started = microtime(true);
            try {
                $response = $client->request('POST', $url, $options);
                $status = $response->getStatusCode();
                if ($status >= 200 && $status < 300) {
                    self::readAnswer($response, $secrets);

                    return;
                }
                $failure = self::httpFailure($response);
                if ($status !== 503) {
                    break;
                }
                $after = $response->getHeaderLine('Retry-After');
                if (ctype_digit($after)) {
                    $delay = min((float) $after, self::MAX_RETRY_DELAY_S);
                }
            } catch (TransferException $e) {
                // Guzzle has no one class for a timeout: an attempt that used its time is not repeated.
                $elapsed = microtime(true) - $started;
                if ($elapsed >= self::CONNECT_TIMEOUT_S) {
                    $failure = 'timed out';
                    break;
                }
                $failure = 'connection failed (' . $e::class . ')';
            }
            if ($attempt < self::ATTEMPTS) {
                usleep((int) ($delay * 1_000_000));
            }
        }
        self::notSent($failure);
    }

    /** @return array<array-key, mixed> the body as a JSON object; empty if it is not one */
    private static function jsonObject(ResponseInterface $response): array
    {
        $parsed = json_decode($response->getBody()->read(self::BODY_LIMIT), true);

        return is_array($parsed) ? $parsed : [];
    }

    /** The status and, if it looks like one, the error code (never the message). */
    private static function httpFailure(ResponseInterface $response): string
    {
        $code = self::jsonObject($response)['code'] ?? null;
        $known = is_string($code) && preg_match(self::CODE, $code) === 1;

        return 'the server answered ' . $response->getStatusCode() . ($known ? " ($code)" : '');
    }

    /**
     * Warn about an answer that does not say the score was accepted.
     *
     * @param list<string> $secrets
     */
    private static function readAnswer(ResponseInterface $response, array $secrets): void
    {
        $answer = self::jsonObject($response);
        if ($response->getStatusCode() !== 200 || !array_key_exists('accepted', $answer)) {
            self::notSent('unexpected answer from the server (' . $response->getStatusCode() . ')');

            return;
        }
        $errors = $answer['errors'] ?? [];
        foreach (is_array($errors) ? $errors : [] as $error) {
            $reason = is_array($error) && is_string($error['reason'] ?? null) ? $error['reason'] : 'no reason given';
            $reason = str_replace($secrets, '***', $reason);
            $shown = mb_substr((string) preg_replace('/\p{Cc}/u', ' ', $reason), 0, self::REASON_LIMIT);
            self::logWarning("ctxflow: score rejected: $shown");
        }
    }
}
