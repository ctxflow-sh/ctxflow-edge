<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

/**
 * The time of one request, from `hrtime()`. It also tells a pause of the process (a serverless freeze, `SIGSTOP`)
 * from a server that does not answer: the time is seen more than 500 ms late, or an error comes just after a gap of
 * that size between two looks at the clock.
 *
 * @internal Not part of the public API.
 */
final class PromptDeadline
{
    private const PAUSE_S = 0.5;
    private const JUST_S = 0.1;

    private readonly float $end;
    private float $seen;
    private float $gapEndedAt = -INF;
    private bool $connected = false;

    public function __construct(float $seconds)
    {
        $this->seen = hrtime(true) / 1e9;
        $this->end = $this->seen + $seconds;
    }

    public function connected(): void
    {
        $this->look();
        $this->connected = true;
    }

    /** The seconds that remain, zero or less when the time is over. */
    public function left(): float
    {
        return $this->end - $this->look();
    }

    /**
     * Whether a pause cut the request that just failed. Before there is a connection only the late end counts: the
     * connect of PHP blocks, so a gap there is also what a slow one looks like.
     */
    public function paused(): bool
    {
        $now = $this->look();

        return $now - $this->end > self::PAUSE_S || ($this->connected && $now - $this->gapEndedAt < self::JUST_S);
    }

    private function look(): float
    {
        $now = hrtime(true) / 1e9;
        if ($now - $this->seen > self::PAUSE_S) {
            $this->gapEndedAt = $now;
        }

        return $this->seen = $now;
    }
}
