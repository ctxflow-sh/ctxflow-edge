<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Normalizer;
use RuntimeException;

/**
 * Chunk and document identity: the same rules as the Python SDK (`ctxflow_otel.text` and `ctxflow_otel.ingest.common`),
 * pinned by the vectors `text-hash.json`, `source-hash.json`, `as-id.json` and `chunk-text-hashes.json`. Plain sha256, no key.
 *
 * NFC needs `ext-intl` (`Normalizer`) for text with non-ASCII characters; ASCII text works without it.
 * Invalid UTF-8 (a lone surrogate in Python) is scrubbed to U+FFFD before hashing, as Node does; the number of U+FFFD for one bad sequence is not specified.
 */
final class Hash
{
    /** Unicode `White_Space`, the same explicit set as Python (`\s` and `trim()` are not it). */
    private const WHITE_SPACE = '/[\x{9}-\x{d}\x{20}\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}]+/u';

    /** Unicode NFC, every run of Unicode white space as one space, trimmed. Case is kept. */
    public static function normalizeText(string $text): string
    {
        $text = self::validUtf8($text);
        if (preg_match('/[^\x00-\x7f]/', $text) === 1) {
            if (!class_exists(Normalizer::class)) {
                throw new RuntimeException('ctxflow: hashing text with non-ASCII characters needs ext-intl (Normalizer)');
            }
            $composed = Normalizer::normalize($text, Normalizer::FORM_C);
            if (!is_string($composed)) {
                throw new RuntimeException('ctxflow: the text could not be normalized (NFC)');
            }
            $text = $composed;
        }

        return trim(preg_replace(self::WHITE_SPACE, ' ', $text) ?? $text, ' ');
    }

    /** sha256 (hex) of the UTF-8 bytes of `normalizeText($text)`; null if nothing is left. */
    public static function textHash(string $text): ?string
    {
        $normalized = self::normalizeText($text);

        return $normalized === '' ? null : hash('sha256', $normalized);
    }

    /** Hash of a text for the data and action hashes: the same as `textHash()`. */
    public static function contentHash(string $text): ?string
    {
        return self::textHash($text);
    }

    /**
     * A chunk id as the store holds it, the one rule on every path: no trimming.
     * A string as it is, an integer as its decimal digits; anything else (a boolean, a float, an array, null) is no id: `''`.
     */
    public static function asId(mixed $value): string
    {
        if (is_string($value)) {
            return $value;
        }

        return is_int($value) ? (string) $value : '';
    }

    /** `ctxflow.source_hash` of a document: plain sha256 (hex) of its bytes (a PHP string is its bytes, UTF-8 for text). */
    public static function sourceHash(string $data): string
    {
        return hash('sha256', $data);
    }

    /**
     * `textHash()` of each chunk text as stored; `''` where there is none.
     *
     * @param iterable<string|null> $texts
     * @return list<string>
     */
    public static function chunkTextHashes(iterable $texts): array
    {
        $hashes = [];
        foreach ($texts as $text) {
            $hashes[] = self::textHash($text ?? '') ?? '';
        }

        return $hashes;
    }

    private static function validUtf8(string $text): string
    {
        if (mb_check_encoding($text, 'UTF-8')) {
            return $text;
        }
        $previous = mb_substitute_character();
        mb_substitute_character(0xFFFD);
        try {
            return mb_scrub($text, 'UTF-8');
        } finally {
            mb_substitute_character($previous);
        }
    }
}
