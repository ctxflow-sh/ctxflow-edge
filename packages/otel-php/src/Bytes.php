<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

/** Bytes as a value of a step: a PHP string does not say whether it is text or bytes, so bytes are wrapped (sdk-spec 4.8). */
final class Bytes
{
    public function __construct(public readonly string $raw) {}
}
