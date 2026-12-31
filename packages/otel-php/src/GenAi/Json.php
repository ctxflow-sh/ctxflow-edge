<?php

declare(strict_types=1);

namespace Ctxflow\Otel\GenAi;

use JsonException;

/**
 * Narrowing of decoded JSON, which is untyped: a value of another shape is "absent", never an error.
 *
 * @internal
 */
final class Json
{
    /**
     * Decode `$text` to an array; null for anything that is not a JSON object or list.
     *
     * @return array<mixed>|null
     */
    public static function decode(string $text): ?array
    {
        try {
            $value = json_decode($text, true, 64, JSON_THROW_ON_ERROR);
        } catch (JsonException) {
            return null;
        }

        return is_array($value) ? $value : null;
    }

    /** Stable text for a span attribute (no escaping of Unicode or slashes). */
    public static function encode(mixed $value): string
    {
        $text = json_encode($value, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PARTIAL_OUTPUT_ON_ERROR);

        return $text === false ? '[]' : $text;
    }

    /**
     * `encode()` of a map by name (the arguments of a tool call): `{}`, not `[]`, when it is empty.
     *
     * @param array<mixed> $map
     */
    public static function object(array $map): string
    {
        return $map === [] ? '{}' : self::encode($map);
    }

    /** @return array<mixed> */
    public static function arr(mixed $value): array
    {
        return is_array($value) ? $value : [];
    }

    public static function str(mixed $value): ?string
    {
        return is_string($value) && $value !== '' ? $value : null;
    }

    public static function int(mixed $value): ?int
    {
        return is_int($value) ? $value : null;
    }
}
