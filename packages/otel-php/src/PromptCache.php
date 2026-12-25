<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Closure;
use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use Psr\SimpleCache\CacheInterface;
use Throwable;

/**
 * The downloaded prompts: one copy per name in the process and, with a PSR-16 cache, one shared by the processes.
 *
 * A fresh copy (60 s) makes no request. PHP has no threads, so who refreshes an older one depends on where it runs:
 * PHP-FPM serves it and downloads when the request ends; any other process downloads in line, within 1 s. PSR-16 has
 * no lock: the process that refreshes first writes the time of the next try in the cache, which keeps the others away
 * except for the few that read before that write. Without a copy every process waits for its own download.
 *
 * Nothing here raises: a failure of the download or of the cache leaves the copy that there is.
 *
 * @internal Not part of the public API.
 */
final class PromptCache
{
    use LogsMessagesTrait;

    private const FRESH_S = 60.0;
    private const FIRST_TIMEOUT_S = 2.0; // of a download with no copy, or after the request
    private const INLINE_TIMEOUT_S = 1.0; // of a refresh that the app waits for
    private const FIRST_RETRY_S = 10.0; // after a failed download with no copy
    private const REFRESH_RETRY_S = 60.0; // after a failed download with a copy
    private const MAX_NAMES = 1000; // the one used longest ago leaves first
    private const KEY_PREFIX = 'ctxflow.prompt.';
    private const KEY_HASH_LENGTH = 48; // with the prefix, within the 64 characters that PSR-16 guarantees

    /** The cache of the blocks that pass none (`Ctxflow::setPromptCache()`). */
    public static ?CacheInterface $default = null;

    /** @var (Closure(): float)|null */
    private static ?Closure $clock = null;

    /** @var array<string, PromptCopy> by name, the last used at the end */
    private static array $copies = [];

    /**
     * Replace the clock of the ages and retries (Unix time in seconds), so that a test can move it; null restores it.
     * The time limit of a request does not use it.
     *
     * @internal For tests only.
     *
     * @param (Closure(): float)|null $clock
     */
    public static function setClock(?Closure $clock): void
    {
        self::$clock = $clock;
    }

    /** The copy of `$name`, downloaded or refreshed as needed. Without an answer, `$cause` says why. */
    public static function lookup(string $name, ?CacheInterface $cache): PromptCopy
    {
        $cache ??= self::$default;
        try {
            $request = PromptRequest::fromEnv($name);
        } catch (Throwable $e) {
            $copy = self::copy($name, null);
            if ($copy->answer === null || !self::isFresh($copy)) {
                self::fail($copy, $name, $e instanceof PromptFailure ? $e->getMessage() : 'not configured');
            }

            return $copy;
        }
        $copy = self::copy($name, $request->target);
        if (self::isFresh($copy)) {
            return $copy;
        }
        self::read($copy, $cache);
        if (self::isFresh($copy) || self::now() < $copy->retryAt) {
            return $copy;
        }
        if ($copy->answer === null) {
            self::download($copy, $name, $request, $cache, self::FIRST_TIMEOUT_S);

            return $copy;
        }
        // Claim the refresh before it starts: one at a time, and the next one 60 s later at the earliest.
        $copy->retryAt = self::now() + self::REFRESH_RETRY_S;
        self::write($copy, $cache);
        if (PHP_SAPI === 'fpm-fcgi') {
            self::downloadAfterResponse($copy, $name, $request, $cache);
        } else {
            self::download($copy, $name, $request, $cache, self::INLINE_TIMEOUT_S);
        }

        return $copy;
    }

    private static function copy(string $name, ?string $target): PromptCopy
    {
        $copy = self::$copies[$name] ?? null;
        unset(self::$copies[$name]);
        // Another endpoint or key is another environment: its copy is never used.
        if ($copy === null || ($target !== null && $copy->target !== $target)) {
            $copy = new PromptCopy($target ?? '');
        }
        self::$copies[$name] = $copy;
        if (count(self::$copies) > self::MAX_NAMES) {
            unset(self::$copies[array_key_first(self::$copies)]);
        }

        return $copy;
    }

    private static function now(): float
    {
        return self::$clock === null ? microtime(true) : (self::$clock)();
    }

    private static function isFresh(PromptCopy $copy): bool
    {
        // The absolute value: a shared cache can hold the time of a host whose clock is a little ahead.
        return $copy->answer !== null && abs(self::now() - $copy->fetchedAt) < self::FRESH_S;
    }

    private static function download(
        PromptCopy $copy,
        string $name,
        PromptRequest $request,
        ?CacheInterface $cache,
        float $timeout,
    ): void {
        try {
            [$status, $etag, $body] = $request->send($copy->etag, $timeout);
            if ($status === 304 && $copy->answer !== null) {
                $copy->fetchedAt = self::now();
            } elseif ($status !== 200) {
                throw new PromptFailure("HTTP $status");
            } elseif (!$copy->take($body, $etag, self::now())) {
                throw new PromptFailure('invalid answer');
            }
            $copy->retryAt = 0.0;
            self::write($copy, $cache);
        } catch (Throwable $e) {
            $copy->retryAt = self::now() + ($copy->answer === null ? self::FIRST_RETRY_S : self::REFRESH_RETRY_S);
            $cause = $e instanceof PromptFailure ? $e->getMessage() : 'no answer';
            self::read($copy, $cache); // another process may have a newer copy: do not write over it
            self::write($copy, $cache);
            self::fail($copy, $name, $cause);
        }
    }

    /** Note `$cause` and log it, once per name and cause. */
    private static function fail(PromptCopy $copy, string $name, string $cause): void
    {
        $copy->cause = $cause;
        if (isset($copy->warned[$cause])) {
            return;
        }
        $copy->warned[$cause] = true;
        $using = $copy->answer === null ? 'the fallback, if any' : 'the last copy';
        self::logWarning("ctxflow: download of prompt '$name' failed: $cause. Using $using.");
    }

    private static function downloadAfterResponse(
        PromptCopy $copy,
        string $name,
        PromptRequest $request,
        ?CacheInterface $cache,
    ): void {
        $refresh = static function () use ($copy, $name, $request, $cache): void {
            if (function_exists('fastcgi_finish_request')) {
                fastcgi_finish_request(); // the response does not wait for the download
            }
            self::download($copy, $name, $request, $cache, self::FIRST_TIMEOUT_S);
        };
        // Registered again from the shutdown, to run after the shutdown functions of the app, which may still write.
        register_shutdown_function(static function () use ($refresh): void {
            register_shutdown_function($refresh);
        });
    }

    /** Take from the cache what is newer than `$copy`. */
    private static function read(PromptCopy $copy, ?CacheInterface $cache): void
    {
        if ($cache === null || $copy->target === '') {
            return;
        }
        try {
            $record = $cache->get(self::key($copy));
            if (!is_array($record)) {
                return;
            }
            $body = $record['body'] ?? null;
            $etag = $record['etag'] ?? null;
            $fetchedAt = $record['fetched_at'] ?? null;
            $retryAt = $record['retry_at'] ?? null;
            $cause = $record['cause'] ?? null;
            // A time further away than any retry is not one of ours.
            $retry = is_float($retryAt) && $retryAt - self::now() <= self::REFRESH_RETRY_S ? $retryAt : 0.0;
            $newer = is_string($body) && is_float($fetchedAt) && $fetchedAt > $copy->fetchedAt
                && $copy->take($body, is_string($etag) ? $etag : null, $fetchedAt);
            $copy->retryAt = $newer ? $retry : max($copy->retryAt, $retry);
            if (is_string($cause) && $copy->answer === null) {
                $copy->cause = $cause;
            }
        } catch (Throwable) {
            // A cache that fails has no copy.
        }
    }

    private static function write(PromptCopy $copy, ?CacheInterface $cache): void
    {
        if ($cache === null || $copy->target === '') {
            return;
        }
        try {
            $cache->set(self::key($copy), [
                'body' => $copy->body,
                'etag' => $copy->etag,
                'fetched_at' => $copy->fetchedAt,
                'retry_at' => $copy->retryAt,
                'cause' => $copy->cause,
            ], $copy->body === null ? (int) self::FIRST_RETRY_S : null);
        } catch (Throwable) {
            // A cache that fails keeps no copy.
        }
    }

    private static function key(PromptCopy $copy): string
    {
        return self::KEY_PREFIX . substr($copy->target, 0, self::KEY_HASH_LENGTH);
    }
}
