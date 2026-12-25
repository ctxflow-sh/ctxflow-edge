<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Composer\InstalledVersions;
use OpenTelemetry\API\Signals;
use OpenTelemetry\Contrib\Otlp\OtlpUtil;
use OpenTelemetry\SDK\Common\Configuration\Configuration;
use SensitiveParameter;

/**
 * The GET of a prompt, over a PHP stream and not curl, Guzzle or a PSR-18 client: an auto-instrumentation of those
 * would give it a span and put the trace headers and the baggage of the app on it, and they cannot bound the time of
 * the whole answer. No redirect is followed, so the key never goes to another host.
 *
 * @internal Not part of the public API.
 */
final readonly class PromptRequest
{
    private const NOT_CONFIGURED = 'not configured: set CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY, or an OTLP traces endpoint ending in /v1/traces with its Authorization header';
    private const PATH = 'v1/prompts/';
    private const NO_ANSWER = 'no answer';
    private const TRACES_PATH = '/v1/traces';
    private const BODY_LIMIT = 16 * 1024 * 1024;
    private const HEAD_LIMIT = 65536;
    private const CHUNK = 65536;
    private const WAIT_US = 20000;

    /** Identifies the endpoint and the key, without holding the key. */
    public string $target;

    /**
     * @param array<array-key, mixed> $url the parts of `parse_url()`
     * @param array<string, string> $tls the TLS files, as options of the `ssl` stream context
     */
    private function __construct(
        private array $url,
        #[SensitiveParameter]
        private string $authorization,
        private array $tls,
    ) {
        $this->target = hash('sha256', implode("\n", [
            self::part($url, 'scheme'), self::part($url, 'host'), (string) self::port($url),
            self::part($url, 'path'), self::part($url, 'query'), $authorization,
        ]));
    }

    /**
     * Where `$name` is downloaded from: `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` when both are set, else the
     * OTLP traces endpoint and its `Authorization` header.
     *
     * @throws PromptFailure when neither is configured
     */
    public static function fromEnv(string $name): self
    {
        $endpoint = Text::trim(self::env('CTXFLOW_CORE_ENDPOINT'));
        $apiKey = Text::trim(self::env('CTXFLOW_API_KEY'));
        if ($endpoint !== '' && $apiKey !== '') {
            $url = parse_url($endpoint);
            $url = $url === false ? [] : $url;
            $url['path'] = rtrim(self::part($url, 'path'), '/') . '/' . self::PATH . $name;

            return self::checked($url, "Bearer $apiKey", []);
        }
        $traces = Text::trim(self::env('OTEL_EXPORTER_OTLP_TRACES_ENDPOINT'));
        if ($traces === '') {
            $base = Text::trim(self::env('OTEL_EXPORTER_OTLP_ENDPOINT'));
            $traces = $base === '' ? '' : rtrim($base, '/') . self::TRACES_PATH;
        }
        $url = parse_url($traces);
        $url = $url === false ? [] : $url;
        $path = rtrim(self::part($url, 'path'), '/');
        if (!str_ends_with($path, self::TRACES_PATH)) {
            throw new PromptFailure(self::NOT_CONFIGURED);
        }
        $url['path'] = substr($path, 0, -strlen('traces')) . 'prompts/' . $name;
        unset($url['query']);
        $tls = [];
        foreach (['CERTIFICATE' => 'cafile', 'CLIENT_CERTIFICATE' => 'local_cert', 'CLIENT_KEY' => 'local_pk'] as $variable => $option) {
            $file = Text::trim(self::env("OTEL_EXPORTER_OTLP_TRACES_$variable") ?: self::env("OTEL_EXPORTER_OTLP_$variable"));
            if ($file !== '') {
                $tls[$option] = $file;
            }
        }

        return self::checked($url, self::authorizationHeader(), $tls);
    }

    /**
     * The status, `ETag` and body of the answer (the body only of a 200), within `$timeout` seconds in total. The name
     * lookup of the system is not bounded: PHP cannot stop it.
     *
     * @return array{int, ?string, string}
     * @throws PromptFailure on no answer in time, a proxy that is not `http://` or a body that is too large
     */
    public function send(?string $etag, float $timeout): array
    {
        $deadline = new PromptDeadline($timeout);
        try {
            return $this->exchange($etag, $timeout, $deadline);
        } catch (PromptFailure $e) {
            if ($e->getMessage() === self::NO_ANSWER && $deadline->paused()) {
                throw new PromptFailure(self::NO_ANSWER, true);
            }
            throw $e;
        }
    }

    /** @return array{int, ?string, string} */
    private function exchange(?string $etag, float $timeout, PromptDeadline $deadline): array
    {
        $secure = self::part($this->url, 'scheme') === 'https';
        $host = self::part($this->url, 'host');
        $port = self::port($this->url);
        $proxy = self::proxy($secure, trim($host, '[]'));
        $context = stream_context_create(['ssl' => $this->tls + ['peer_name' => trim($host, '[]')]]);
        $address = $proxy === null ? "$host:$port" : $proxy[0];
        $stream = @stream_socket_client("tcp://$address", $code, $message, $timeout, STREAM_CLIENT_CONNECT, $context);
        if ($stream === false) {
            throw new PromptFailure(self::NO_ANSWER);
        }
        $deadline->connected();
        stream_set_blocking($stream, false);
        $path = self::part($this->url, 'path');
        $query = self::part($this->url, 'query');
        $path .= $query === '' ? '' : "?$query";
        if ($proxy !== null && $secure) {
            self::write($stream, "CONNECT $host:$port HTTP/1.1\r\nHost: $host:$port\r\n{$proxy[1]}\r\n", $deadline);
            $buffer = '';
            if (self::head($stream, $buffer, $deadline)[0] !== 200) {
                throw new PromptFailure(self::NO_ANSWER);
            }
        }
        if ($secure) {
            self::encrypt($stream, $deadline);
        }
        $authority = isset($this->url['port']) ? "$host:$port" : $host;
        $request = 'GET ' . ($proxy !== null && !$secure ? "http://$authority$path" : $path) . " HTTP/1.1\r\n"
            . "Host: $authority\r\nAuthorization: {$this->authorization}\r\nAccept: application/json\r\n"
            . 'User-Agent: ctxflow-otel-php/' . (InstalledVersions::getPrettyVersion(Ctxflow::DISTRO_NAME) ?? 'unknown') . "\r\n"
            . ($etag !== null && self::isHeaderValue($etag) ? "If-None-Match: $etag\r\n" : '')
            . ($proxy !== null && !$secure ? $proxy[1] : '')
            . "Connection: close\r\n\r\n";
        self::write($stream, $request, $deadline);
        $buffer = '';
        do {
            [$status, $headers] = self::head($stream, $buffer, $deadline);
        } while ($status < 200);
        $body = $status === 200 ? self::body($stream, $buffer, $headers, $deadline) : '';

        return [$status, $headers['etag'] ?? null, $body];
    }

    /**
     * @param array<array-key, mixed> $url
     * @param array<string, string> $tls
     */
    private static function checked(array $url, #[SensitiveParameter] string $authorization, array $tls): self
    {
        $scheme = strtolower(self::part($url, 'scheme'));
        $target = self::part($url, 'host') . self::part($url, 'path') . self::part($url, 'query');
        if (!in_array($scheme, ['http', 'https'], true) || self::part($url, 'host') === ''
            || preg_match('/[\x00-\x20\x7f]/', $target) === 1 || !self::isHeaderValue($authorization)) {
            throw new PromptFailure(self::NOT_CONFIGURED);
        }
        $url['scheme'] = $scheme;

        return new self($url, $authorization, $tls);
    }

    private static function isHeaderValue(#[SensitiveParameter] string $value): bool
    {
        return $value !== '' && preg_match('/[\x00-\x08\x0a-\x1f\x7f]/', $value) === 0;
    }

    /** The `Authorization` of the OTLP headers, resolved by the exporter's own code; `''` without one. */
    private static function authorizationHeader(): string
    {
        foreach (OtlpUtil::getHeaders(Signals::TRACE) as $name => $value) {
            if (strtolower((string) $name) === 'authorization' && is_string($value)) {
                return trim($value);
            }
        }

        return '';
    }

    /** A variable as the OpenTelemetry SDK reads it (environment, `$_SERVER` or ini); `''` when it is not set. */
    private static function env(string $name): string
    {
        $value = Configuration::has($name) ? Configuration::getMixed($name) : '';

        return is_scalar($value) ? (string) $value : '';
    }

    /**
     * The `[host:port, Proxy-Authorization line]` of the proxy of the environment for `$host`, or null. The same
     * variables as the exporter's HTTP client: `HTTP_PROXY` only on the command line (a web server sets it from a
     * `Proxy` request header), `HTTPS_PROXY` and `NO_PROXY`.
     *
     * @return array{string, string}|null
     */
    private static function proxy(bool $secure, string $host): ?array
    {
        $names = $secure ? ['https_proxy', 'HTTPS_PROXY'] : (PHP_SAPI === 'cli' ? ['http_proxy', 'HTTP_PROXY'] : ['http_proxy']);
        $proxy = '';
        foreach ($names as $name) {
            $proxy = $proxy ?: trim((string) getenv($name));
        }
        if ($proxy === '') {
            return null;
        }
        foreach (explode(',', (string) (getenv('no_proxy') ?: getenv('NO_PROXY'))) as $entry) {
            $entry = ltrim(trim($entry), '.');
            if ($entry === '*' || ($entry !== '' && ($host === $entry || str_ends_with($host, ".$entry")))) {
                return null;
            }
        }
        $parts = parse_url(str_contains($proxy, '://') ? $proxy : "http://$proxy");
        if ($parts === false || !isset($parts['host'])) {
            throw new PromptFailure(self::NO_ANSWER);
        }
        if (($parts['scheme'] ?? '') !== 'http') {
            throw new PromptFailure('proxy scheme not supported');
        }
        $user = isset($parts['user'])
            ? 'Proxy-Authorization: Basic ' . base64_encode(rawurldecode($parts['user']) . ':' . rawurldecode($parts['pass'] ?? '')) . "\r\n"
            : '';

        return [$parts['host'] . ':' . ($parts['port'] ?? 80), $user];
    }

    /** @param array<array-key, mixed> $url */
    private static function part(array $url, string $key): string
    {
        return is_string($url[$key] ?? null) ? $url[$key] : '';
    }

    /** @param array<array-key, mixed> $url */
    private static function port(array $url): int
    {
        return is_int($url['port'] ?? null) ? $url['port'] : (self::part($url, 'scheme') === 'https' ? 443 : 80);
    }

    /**
     * Wait a moment for `$stream`; the failure when the time is over.
     *
     * @param resource $stream
     */
    private static function wait($stream, bool $forWrite, PromptDeadline $deadline): void
    {
        $left = (int) ($deadline->left() * 1e6);
        if ($left <= 0) {
            throw new PromptFailure(self::NO_ANSWER);
        }
        $read = $forWrite ? null : [$stream];
        $write = $forWrite ? [$stream] : null;
        $except = null;
        if (@stream_select($read, $write, $except, 0, min($left, self::WAIT_US)) === false) {
            usleep(1000);
        }
    }

    /** @param resource $stream */
    private static function encrypt($stream, PromptDeadline $deadline): void
    {
        while (($done = @stream_socket_enable_crypto($stream, true, STREAM_CRYPTO_METHOD_TLS_CLIENT)) !== true) {
            if ($done === false) {
                throw new PromptFailure(self::NO_ANSWER);
            }
            self::wait($stream, false, $deadline);
        }
    }

    /** @param resource $stream */
    private static function write($stream, #[SensitiveParameter] string $data, PromptDeadline $deadline): void
    {
        while ($data !== '') {
            // `fputs`, not `fwrite`: the auto-instrumentation of PHP I/O gives `fwrite` a span.
            $written = @fputs($stream, $data);
            if ($written === false) {
                throw new PromptFailure(self::NO_ANSWER);
            }
            $data = substr($data, $written);
            if ($data !== '') {
                self::wait($stream, true, $deadline);
            }
        }
    }

    /**
     * Add what arrives to `$buffer`; false at the end of the stream.
     *
     * @param resource $stream
     */
    private static function receive($stream, string &$buffer, PromptDeadline $deadline): bool
    {
        while (true) {
            if ($deadline->left() <= 0) {
                throw new PromptFailure(self::NO_ANSWER);
            }
            $chunk = @stream_get_contents($stream, self::CHUNK);
            if ($chunk !== false && $chunk !== '') {
                $buffer .= $chunk;

                return true;
            }
            if (feof($stream)) {
                return false;
            }
            self::wait($stream, false, $deadline);
        }
    }

    /**
     * The status and the headers (lower-case names) of the next response; `$buffer` keeps what follows them.
     *
     * @param resource $stream
     * @return array{int, array<string, string>}
     */
    private static function head($stream, string &$buffer, PromptDeadline $deadline): array
    {
        while (($end = strpos($buffer, "\r\n\r\n")) === false) {
            if (strlen($buffer) > self::HEAD_LIMIT || !self::receive($stream, $buffer, $deadline)) {
                throw new PromptFailure(self::NO_ANSWER);
            }
        }
        $lines = explode("\r\n", substr($buffer, 0, $end));
        $buffer = substr($buffer, $end + 4);
        if (preg_match('#\AHTTP/1\.[01] (\d{3})#', $lines[0], $match) !== 1) {
            throw new PromptFailure(self::NO_ANSWER);
        }
        $headers = [];
        foreach (array_slice($lines, 1) as $line) {
            [$name, $value] = explode(':', $line, 2) + [1 => ''];
            $headers[strtolower($name)] = trim($value);
        }

        return [(int) $match[1], $headers];
    }

    /**
     * The body: chunked, of `Content-Length` bytes, or up to the end of the stream.
     *
     * @param resource $stream
     * @param array<string, string> $headers
     */
    private static function body($stream, string $buffer, array $headers, PromptDeadline $deadline): string
    {
        $chunked = str_contains(strtolower($headers['transfer-encoding'] ?? ''), 'chunked');
        $length = !$chunked && ctype_digit($headers['content-length'] ?? '') ? (int) $headers['content-length'] : null;
        $body = '';
        $offset = 0;
        while (true) {
            if ($chunked && self::dechunk($buffer, $offset, $body)) {
                break;
            }
            if (($length ?? 0) > self::BODY_LIMIT || strlen($buffer) - $offset > self::BODY_LIMIT || strlen($body) > self::BODY_LIMIT) {
                throw new PromptFailure('invalid answer: the body is too large');
            }
            if ($length !== null && strlen($buffer) >= $length) {
                return substr($buffer, 0, $length);
            }
            if (!self::receive($stream, $buffer, $deadline)) {
                if ($chunked || $length !== null) {
                    throw new PromptFailure(self::NO_ANSWER); // cut short
                }

                return $buffer;
            }
        }
        if (strlen($body) > self::BODY_LIMIT) {
            throw new PromptFailure('invalid answer: the body is too large');
        }

        return $body;
    }

    /** Move the whole chunks of `$buffer` from `$offset` to `$body`; true after the last one. */
    private static function dechunk(string $buffer, int &$offset, string &$body): bool
    {
        while (($end = strpos($buffer, "\r\n", $offset)) !== false) {
            $digits = trim(explode(';', substr($buffer, $offset, $end - $offset))[0]);
            if (!ctype_xdigit($digits) || strlen($digits) > 8) {
                throw new PromptFailure('invalid answer');
            }
            $size = (int) hexdec($digits);
            if ($size === 0) {
                return true;
            }
            if ($size > self::BODY_LIMIT) {
                throw new PromptFailure('invalid answer: the body is too large');
            }
            if (strlen($buffer) < $end + 2 + $size + 2) {
                break;
            }
            $body .= substr($buffer, $end + 2, $size);
            $offset = $end + 2 + $size + 2;
        }

        return false;
    }
}
