<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use RuntimeException;

/**
 * A download that gave nothing; the message is the cause and never holds a key.
 *
 * @internal Not part of the public API.
 */
final class PromptFailure extends RuntimeException {}
