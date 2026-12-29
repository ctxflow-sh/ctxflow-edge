<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

/**
 * What this process knows of one prompt.
 *
 * @internal Not part of the public API.
 */
final class PromptCopy
{
    private const TOTAL_WEIGHT = 100;
    private const MAX_VERSION = 2147483647;

    /** @var array{seed: string, variants: non-empty-list<array{version: int, weight: int, text: string}>}|null */
    public ?array $answer = null;

    /** The download body that `$answer` comes from, as the PSR-16 cache holds it. */
    public ?string $body = null;

    public ?string $etag = null;

    /** When the server gave or confirmed the copy (Unix time). */
    public float $fetchedAt = 0.0;

    /** When a download last succeeded or failed; a released turn is not a try. */
    public float $triedAt = 0.0;

    /** No download before this time. */
    public float $retryAt = 0.0;

    /** A pause was forgiven and no download has succeeded since: the next one is a failure. */
    public bool $pauseForgiven = false;

    /** Why the last download failed. */
    public string $cause = 'no answer';

    /** @var array<string, true> causes already logged */
    public array $warned = [];

    public function __construct(public string $target = '') {}

    /** Take `$body` as the copy; false, and nothing changes, when it is not a download answer that can be used. */
    public function take(string $body, ?string $etag, float $fetchedAt): bool
    {
        $answer = self::parse($body);
        if ($answer === null) {
            return false;
        }
        [$this->answer, $this->body, $this->etag, $this->fetchedAt] = [$answer, $body, $etag, $fetchedAt];

        return true;
    }

    /**
     * The seed and the variants, in ascending version, of a download body; null when it is not JSON, has no seed or
     * no variants, a repeated version or weights that do not sum 100.
     *
     * @return array{seed: string, variants: non-empty-list<array{version: int, weight: int, text: string}>}|null
     */
    private static function parse(string $body): ?array
    {
        $parsed = json_decode($body);
        if (!$parsed instanceof \stdClass || !is_string($parsed->seed ?? null) || !is_array($parsed->variants ?? null)) {
            return null;
        }
        $variants = [];
        $total = 0;
        foreach ($parsed->variants as $item) {
            if (!$item instanceof \stdClass) {
                return null;
            }
            $version = $item->version ?? null;
            $weight = $item->weight ?? null;
            $text = $item->text ?? null;
            if (!is_int($version) || $version < 1 || $version > self::MAX_VERSION || isset($variants[$version])) {
                return null;
            }
            if (!is_int($weight) || $weight < 1 || $weight > self::TOTAL_WEIGHT || !is_string($text)) {
                return null;
            }
            $variants[$version] = ['version' => $version, 'weight' => $weight, 'text' => $text];
            $total += $weight;
        }
        if ($variants === [] || $total !== self::TOTAL_WEIGHT) {
            return null;
        }
        ksort($variants);

        return ['seed' => $parsed->seed, 'variants' => array_values($variants)];
    }
}
