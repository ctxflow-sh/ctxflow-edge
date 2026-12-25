<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

/**
 * The context value of a `prompt()` block.
 *
 * `$ended` is set only by an end out of order: the contexts activated after the block still hold its mark, so their
 * spans take the one around it. A normal end sets nothing, and work that started inside keeps the mark.
 *
 * @internal Not part of the public API.
 */
final class PromptMark
{
    public bool $ended = false;

    public function __construct(
        public readonly string $name,
        public readonly ?int $version,
        private ?self $outer,
    ) {}

    /** This mark, or the first one around it that has not ended. It also unlinks the ended ones. */
    public function live(): ?self
    {
        $this->outer = $this->outer?->live();

        return $this->ended ? $this->outer : $this;
    }
}
