<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use OpenTelemetry\API\Behavior\LogsMessagesTrait;
use Throwable;

/**
 * Runs instrumentation code so that it never breaks the app: a failure is logged once and the call goes on.
 *
 * @internal
 */
final class Guard
{
    use LogsMessagesTrait;

    /** @var array<string, true> */
    private static array $warned = [];

    /**
     * @template T
     * @param callable(): T $block
     * @return T|null null when the block failed
     */
    public static function run(callable $block): mixed
    {
        try {
            return $block();
        } catch (Throwable $e) {
            self::warnOnce('failed', 'failed, the call goes on without a span: ' . $e->getMessage());

            return null;
        }
    }

    public static function warnOnce(string $key, string $message): void
    {
        if (!isset(self::$warned[$key])) {
            self::$warned[$key] = true;
            self::logWarning('ctxflow prism instrumentation: ' . $message);
        }
    }
}
