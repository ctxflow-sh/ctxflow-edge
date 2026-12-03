<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use InvalidArgumentException;

/** A thing a step takes or makes, declared by the application: its kind, id and version (sdk-spec 4.8). */
final class Artifact
{
    public const MAX_ID_LENGTH = 1024;

    public readonly string $id;
    public readonly ?string $hash;

    /**
     * @param string $kind `[a-z][a-z0-9_.-]{0,63}`
     * @param mixed $id text of 1 to 1024 characters, as it is, or an integer (its digits)
     * @param mixed $hash null, or the version of the artifact as the application knows it: text of 1 to 256 characters
     * @throws InvalidArgumentException on a bad argument; the message starts with its name
     */
    public function __construct(public readonly string $kind, mixed $id, mixed $hash = null)
    {
        if (preg_match('/^[a-z][a-z0-9_.-]{0,63}$/D', $kind) !== 1) {
            throw new InvalidArgumentException('kind must match [a-z][a-z0-9_.-]{0,63}');
        }
        $this->id = is_int($id) ? (string) $id : self::text('id', $id, self::MAX_ID_LENGTH);
        $this->hash = $hash === null ? null : self::text('hash', $hash, IdentityProcessor::MAX_LENGTH);
    }

    private static function text(string $name, mixed $value, int $max): string
    {
        if (!is_string($value) || $value === '' || !mb_check_encoding($value, 'UTF-8')) {
            throw new InvalidArgumentException("$name must be non-empty UTF-8 text" . ($name === 'id' ? ' or an integer' : ''));
        }
        if (Text::length($value) > $max) {
            throw new InvalidArgumentException("$name is longer than $max characters");
        }

        return $value;
    }
}
