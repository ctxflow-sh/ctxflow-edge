<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Composer\InstalledVersions;
use Ctxflow\Semconv\Semconv;
use GuzzleHttp\Client;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use OpenTelemetry\API\Trace\Span;
use OpenTelemetry\Contrib\Otlp\OtlpUtil;
use OpenTelemetry\API\Signals;
use OpenTelemetry\SDK\Common\Configuration\Configuration;
use OpenTelemetry\SDK\Common\Configuration\Variables;
use OpenTelemetry\SDK\Sdk;
use Psr\Http\Message\ResponseInterface;
use RuntimeException;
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
    private const FRAGMENT = 8; // a reason with this many characters in a row of a secret is withheld
    private const CODE_LIMIT = 1_000_000;
    private const TRACE_ID = '/\A(?!0{32})[0-9a-fA-F]{32}\z/';
    private const SPAN_ID = '/\A(?!0{16})[0-9a-fA-F]{16}\z/';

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
            $body = json_encode(['scores' => [$entry]], JSON_THROW_ON_ERROR);
            $texts = array_values(array_filter([$entry['text'] ?? null, $entry['comment'] ?? null], is_string(...)));
            self::post($url, $body, $texts);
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
     * @return array{headers: array<string, string>, timeout: float, connect_timeout: float, allow_redirects: false, http_errors: false, stream?: true, verify?: non-empty-string, cert?: non-empty-string, ssl_key?: non-empty-string}
     */
    private static function options(): array
    {
        $headers = [];
        foreach (OtlpUtil::getHeaders(Signals::TRACE) as $key => $header) {
            if (is_string($header)) { // the exporter gives only strings
                $headers[strtolower((string) $key)] = $header;
            }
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
        if (!function_exists('curl_exec')) {
            // Without cURL the timeout bounds each read only: the body is read here, against the clock.
            $options['stream'] = true;
        }
        $certificate = self::tlsFile('CERTIFICATE');
        if ($certificate !== '') {
            $options['verify'] = $certificate;
        }
        $clientCertificate = self::tlsFile('CLIENT_CERTIFICATE');
        if ($clientCertificate !== '') {
            $options['cert'] = $clientCertificate;
        }
        $clientKey = self::tlsFile('CLIENT_KEY');
        if ($clientKey !== '') {
            $options['ssl_key'] = $clientKey;
        }

        return $options;
    }

    /** The TLS file of the trace exporter named by `$suffix`; empty when none is set. */
    private static function tlsFile(string $suffix): string
    {
        return self::setting("OTEL_EXPORTER_OTLP_TRACES_$suffix") ?: self::setting("OTEL_EXPORTER_OTLP_$suffix");
    }

    /**
     * POST `$body`, with one retry on a 503 or a connection fault.
     *
     * @param list<string> $texts the text and comment of the score, which never reach a log
     */
    private static function post(string $url, string $body, array $texts): void
    {
        $client = new Client();
        $options = self::options() + ['body' => $body];
        $secrets = $texts;
        foreach (OtlpUtil::getHeaders(Signals::TRACE) as $name => $value) {
            if (strtolower((string) $name) === 'user-agent') {
                continue;
            }
            foreach (is_array($value) ? $value : [$value] as $key) {
                if (is_string($key)) {
                    $parts = preg_split('/\s+/', $key, -1, PREG_SPLIT_NO_EMPTY) ?: [];
                    $secrets = [...$secrets, $key, ...array_slice($parts, -1)];
                }
            }
        }
        $secrets = array_values(array_filter($secrets, static fn(string $secret): bool => $secret !== ''));
        $failure = '';
        for ($attempt = 1; $attempt <= self::ATTEMPTS; $attempt++) {
            $delay = self::RETRY_DELAY_S;
            $started = microtime(true);
            try {
                $response = $client->request('POST', $url, $options);
                $status = $response->getStatusCode();
                $answer = self::jsonObject($response, $started + self::TIMEOUT_S);
                if ($status >= 200 && $status < 300) {
                    self::readAnswer($status, $answer, $secrets);

                    return;
                }
                $failure = self::httpFailure($status, $answer);
                if ($status !== 503) {
                    break;
                }
                $after = $response->getHeaderLine('Retry-After');
                if (ctype_digit($after)) {
                    $delay = min((float) $after, self::MAX_RETRY_DELAY_S);
                }
            } catch (RuntimeException $e) {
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

    /**
     * The body as a JSON object; empty if it is not one. A body still coming at `$deadline` is a timeout.
     *
     * @return array<array-key, mixed>
     */
    private static function jsonObject(ResponseInterface $response, float $deadline): array
    {
        $stream = $response->getBody();
        $body = '';
        while (strlen($body) < self::BODY_LIMIT && !$stream->eof()) {
            $body .= $stream->read(1024);
            if (microtime(true) >= $deadline) {
                throw new RuntimeException('timed out');
            }
        }
        $parsed = json_decode($body, true);

        return is_array($parsed) ? $parsed : [];
    }

    /**
     * The status and the error code if it is a number: nothing else of the answer is logged.
     *
     * @param array<array-key, mixed> $answer
     */
    private static function httpFailure(int $status, array $answer): string
    {
        $code = $answer['code'] ?? null;
        $numbered = is_int($code) && $code >= 0 && $code < self::CODE_LIMIT;
        $hint = $status === 404
            ? ': check that the endpoint is a ctxflow server that accepts scores, not a collector'
            : '';

        return "the server answered $status" . ($numbered ? " (code $code)" : '') . $hint;
    }

    /**
     * `$reason` from the server without the secrets, printable and short. It is withheld whole if a piece of a secret
     * is still in it (a cut or recased echo).
     *
     * @param list<string> $secrets
     */
    private static function safeReason(string $reason, array $secrets): string
    {
        usort($secrets, static fn(string $a, string $b): int => strlen($b) <=> strlen($a));
        $clean = str_replace($secrets, '***', $reason);
        $shown = (string) preg_replace('/\p{Cc}/u', ' ', mb_substr($clean, 0, self::REASON_LIMIT));
        $lowered = mb_strtolower($shown);
        $folded = array_map(mb_strtolower(...), $secrets);
        for ($at = 0; $at + self::FRAGMENT <= mb_strlen($lowered); $at++) {
            $piece = mb_substr($lowered, $at, self::FRAGMENT);
            foreach ($folded as $secret) {
                if (str_contains($secret, $piece)) {
                    return 'reason withheld';
                }
            }
        }

        return $shown;
    }

    /**
     * Warn about an answer that does not say the score was accepted.
     *
     * @param array<array-key, mixed> $answer
     * @param list<string> $secrets
     */
    private static function readAnswer(int $status, array $answer, array $secrets): void
    {
        if ($status !== 200 || !array_key_exists('accepted', $answer)) {
            self::notSent("unexpected answer from the server ($status)");

            return;
        }
        $errors = $answer['errors'] ?? null;
        if (!is_array($errors) || $errors === []) {
            return;
        }
        $first = reset($errors);
        $reason = is_array($first) && is_string($first['reason'] ?? null)
            ? self::safeReason($first['reason'], $secrets)
            : 'no reason given';
        self::logWarning("ctxflow: score rejected: $reason");
    }
}
