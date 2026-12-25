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
 * PHP-FPM serves it and downloads when the request ends, with 2 s for all the prompts of the request and the session
 * closed, so that the next request of the user does not wait; any other process downloads in line, within 1 s. PSR-16 has
 * no lock: the process that refreshes first writes the time of the next try in the cache, which keeps the others away
 * except for the few that read before that write. Without a copy every process waits for its own download.
 *
 * A refresh that a pause of the process cuts (a serverless freeze) is no failure: its turn is released, with no warning,
 * and a later block tries again. A busy process or a slow name lookup give the same signal, so only one is forgiven
 * until a download succeeds; the count is kept with the copy in the cache.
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
    private const CACHE_TTL_S = 2592000; // 30 days from the last write: the entry of a rotated key goes away
    private const MIN_TIMEOUT_S = 0.05; // less is no time for a download
    private const EARLY_S = 0.01; // a timeout of the system can end this much before its time
    private const MAX_NAMES = 1000; // the one used longest ago leaves first
    private const KEY_PREFIX = 'ctxflow.prompt.';
    private const KEY_HASH_LENGTH = 48; // with the prefix, within the 64 characters that PSR-16 guarantees
    private const HTTP_CAUSES = [
        401 => 'HTTP 401 (the key was not accepted)',
        404 => 'HTTP 404 (nothing with this name is published for the key, or the server does not support prompt download)',
    ];

    /** The cache of the blocks that pass none (`Ctxflow::setPromptCache()`). */
    public static ?CacheInterface $default = null;

    /** @var (Closure(): float)|null */
    private static ?Closure $clock = null;

    /** @var array<string, PromptCopy> by name, the last used at the end */
    private static array $copies = [];

    /** @var list<array{PromptCopy, string, PromptRequest, ?CacheInterface}> the refreshes that wait for the response */
    private static array $deferred = [];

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
            if (!self::isFresh($copy)) {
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

    /** False, with nothing noted, when the download failed because the time shared until `$shared` was over. */
    private static function download(
        PromptCopy $copy,
        string $name,
        PromptRequest $request,
        ?CacheInterface $cache,
        float $timeout,
        ?float $shared = null,
    ): bool {
        try {
            [$status, $etag, $body] = $request->send($copy->etag, $timeout);
            if ($status === 304 && $copy->answer !== null) {
                $copy->fetchedAt = self::now();
            } elseif ($status !== 200) {
                throw new PromptFailure(self::HTTP_CAUSES[$status] ?? "HTTP $status");
            } elseif (!$copy->take($body, $etag, self::now())) {
                throw new PromptFailure('invalid answer');
            }
            $copy->retryAt = 0.0;
            $copy->triedAt = self::now();
            $copy->pauseForgiven = false;
            self::write($copy, $cache);
        } catch (Throwable $e) {
            if ($shared !== null && hrtime(true) / 1e9 >= $shared - self::EARLY_S) {
                return false;
            }
            self::downloadFailed($copy, $name, $cache, $e);
        }

        return true;
    }

    /** Note a failed download and when the next one can be; a pause of the process is forgiven once. */
    private static function downloadFailed(PromptCopy $copy, string $name, ?CacheInterface $cache, Throwable $e): void
    {
        if ($e instanceof PromptFailure && $e->paused && $copy->answer !== null && !$copy->pauseForgiven) {
            self::release($copy, $cache, true);

            return;
        }
        $copy->retryAt = self::now() + ($copy->answer === null ? self::FIRST_RETRY_S : self::REFRESH_RETRY_S);
        $cause = $e instanceof PromptFailure ? $e->getMessage() : 'no answer';
        self::read($copy, $cache); // another process may have a newer copy: do not write over it
        $copy->cause = $cause;
        $copy->triedAt = self::now();
        self::write($copy, $cache);
        self::fail($copy, $name, $cause);
    }

    /** Give the turn back, also in the shared cache: the next block that finds the old copy refreshes it. */
    private static function release(PromptCopy $copy, ?CacheInterface $cache, bool $forgivenPause = false): void
    {
        self::read($copy, $cache);
        $copy->retryAt = 0.0; // after the read, which has the claim
        $copy->pauseForgiven = $copy->pauseForgiven || $forgivenPause;
        self::write($copy, $cache);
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
        self::$deferred[] = [$copy, $name, $request, $cache];
        if (count(self::$deferred) > 1) {
            return;
        }
        // Registered again from the shutdown, to run after the shutdown functions of the app, which may still write.
        register_shutdown_function(static function (): void {
            register_shutdown_function(self::downloadDeferred(...));
        });
    }

    /**
     * The refreshes of the request, one after the other, all within the same 2 s. The one tried longest ago goes first,
     * so that a prompt left without time is ahead of the ones that had it, and one that always hangs is not.
     */
    private static function downloadDeferred(): void
    {
        if (function_exists('fastcgi_finish_request')) {
            fastcgi_finish_request(); // the response does not wait for the downloads
        }
        self::closeSession();
        [$jobs, self::$deferred] = [self::$deferred, []];
        usort($jobs, static fn(array $a, array $b): int => $a[0]->triedAt <=> $b[0]->triedAt);
        $deadline = hrtime(true) / 1e9 + self::FIRST_TIMEOUT_S;
        foreach ($jobs as $index => [$copy, $name, $request, $cache]) {
            $left = $deadline - hrtime(true) / 1e9;
            // The first one has all the time: its failure is one of the server. Another one that runs out of it was
            // not tried in full, so it keeps its copy and the next request tries it again.
            if ($left < self::MIN_TIMEOUT_S
                || !self::download($copy, $name, $request, $cache, $left, $index === 0 ? null : $deadline)) {
                self::release($copy, $cache);
            }
        }
    }

    /** The session stays locked until it is closed: the next request of the user would wait for the downloads. */
    private static function closeSession(): void
    {
        try {
            if (function_exists('session_status') && session_status() === PHP_SESSION_ACTIVE) {
                session_write_close();
            }
        } catch (Throwable $e) {
            self::logWarning('ctxflow: the session could not be closed: ' . $e::class);
        }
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
            $triedAt = $record['tried_at'] ?? null;
            // A time further away than any retry is not one of ours.
            $retry = is_float($retryAt) && $retryAt - self::now() <= self::REFRESH_RETRY_S ? $retryAt : 0.0;
            $newer = is_string($body) && is_float($fetchedAt) && $fetchedAt > $copy->fetchedAt
                && $copy->take($body, is_string($etag) ? $etag : null, $fetchedAt);
            $copy->retryAt = $newer ? $retry : max($copy->retryAt, $retry);
            $copy->pauseForgiven = ($record['pause_forgiven'] ?? null) === true;
            // A time still to come is of a host with a fast clock: it would put the prompt last for the others.
            if (is_float($triedAt) && $triedAt <= self::now()) {
                $copy->triedAt = max($copy->triedAt, $triedAt);
            }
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
                'tried_at' => $copy->triedAt,
                'cause' => $copy->cause,
                'pause_forgiven' => $copy->pauseForgiven,
            ], $copy->body === null ? (int) self::FIRST_RETRY_S : self::CACHE_TTL_S);
        } catch (Throwable) {
            // A cache that fails keeps no copy.
        }
    }

    private static function key(PromptCopy $copy): string
    {
        return self::KEY_PREFIX . substr($copy->target, 0, self::KEY_HASH_LENGTH);
    }
}
