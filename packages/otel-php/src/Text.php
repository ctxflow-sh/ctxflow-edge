<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

/** Unicode-aware string helpers (PHP `trim()` and `strlen()` are ASCII and byte based). */
final class Text
{
    /** Characters that Python `str.strip()` removes (sdk-spec 2.1): White_Space plus U+001C-U+001F. */
    private const SPACE = '[\x{9}-\x{d}\x{1c}-\x{20}\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}]';

    /** Trim Unicode white space from both ends. */
    public static function trim(string $value): string
    {
        return preg_replace('/^' . self::SPACE . '+|' . self::SPACE . '+$/u', '', $value) ?? $value;
    }

    /** Length in Unicode code points (not bytes, not UTF-16 units). */
    public static function length(string $value): int
    {
        return mb_strlen($value, 'UTF-8');
    }
}
