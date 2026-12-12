<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

/**
 * Whether a `conversation()` / `pipeline()` block marked a span: the identity processor sets it when it applies the
 * block's local mark to a span that starts inside, and the block sets it when it marks the span active at entry.
 *
 * @internal Not part of the public API.
 */
final class MarkUse
{
    public bool $used = false;
}
