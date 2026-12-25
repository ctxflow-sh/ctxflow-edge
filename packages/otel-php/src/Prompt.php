<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use InvalidArgumentException;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ScopeInterface;
use Psr\SimpleCache\CacheInterface;
use RuntimeException;
use Throwable;

/**
 * The prompt of a block: what `prompt()` gives to it (sdk-spec 4.11). `$version` is null when `$text` is the fallback
 * of the app.
 */
final class Prompt
{
    private const NAME = '/\A[a-z0-9][a-z0-9._-]{0,127}\z/';
    private const VARIABLE = '/\{\{[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*\}\}/';
    private const BUCKETS = 100;

    private function __construct(
        public readonly string $name,
        public readonly ?int $version,
        public readonly string $text,
        private readonly PromptMark $mark,
        private ?ScopeInterface $scope,
    ) {}

    /**
     * Choose the version of the prompt `$name` and make its marks current; the caller MUST `end()` the result (use
     * `finally`). See `prompt()` for the arguments.
     *
     * @throws InvalidArgumentException on a bad argument; the message starts with its name
     * @throws RuntimeException when the prompt cannot be downloaded and there is no `$fallback`
     */
    public static function start(
        string $name,
        ?string $key = null,
        ?string $fallback = null,
        ?CacheInterface $cache = null,
    ): self {
        if (preg_match(self::NAME, $name) !== 1) {
            throw new InvalidArgumentException('name must match [a-z0-9][a-z0-9._-]{0,127}');
        }
        $checkedKey = $key === null ? null : Conversation::text('key', $key);
        $copy = PromptCache::lookup($name, $cache);
        if ($copy->answer !== null) {
            $chosenKey = $checkedKey ?? Conversation::currentId() ?? '';
            [$version, $text] = self::assign($copy->answer, $chosenKey !== '' ? $chosenKey : bin2hex(random_bytes(16)));
        } elseif ($fallback !== null) {
            [$version, $text] = [null, $fallback];
        } else {
            throw new RuntimeException("prompt '$name' is not available and has no fallback: {$copy->cause}");
        }
        $context = Context::getCurrent();
        $outer = $context->get(IdentityProcessor::promptKey());
        $mark = new PromptMark($name, $version, $outer instanceof PromptMark ? $outer->live() : null);

        return new self($name, $version, $text, $mark, $context->with(IdentityProcessor::promptKey(), $mark)->activate());
    }

    /**
     * Take the marks of the block away. A second call does nothing, and it never raises: blocks of one context can end
     * in another order than they started (two generators read in turns), or in another fiber.
     */
    public function end(): void
    {
        $scope = $this->scope;
        if ($scope === null) {
            return;
        }
        $this->scope = null;
        // The debug scope of OpenTelemetry (`zend.assertions=1`) reports such an end with `trigger_error()`.
        set_error_handler(static fn(): bool => true);
        try {
            if (($scope->detach() & ScopeInterface::MISMATCH) !== 0) {
                $this->mark->ended = true;
            }
        } catch (Throwable) {
            // The end of a block never raises.
        } finally {
            restore_error_handler();
        }
    }

    /**
     * `$text` with each `{{variable}}` replaced by its argument, in one pass (a value is never expanded). Names are
     * named arguments, or the string keys of a spread array: `render(...$values)`. An extra argument is ignored.
     *
     * @throws InvalidArgumentException on a missing variable or a value that is not a string; the message names it
     */
    public function render(mixed ...$variables): string
    {
        return (string) preg_replace_callback(self::VARIABLE, function (array $match) use ($variables): string {
            $name = $match[1];
            if (!array_key_exists($name, $variables)) {
                throw new InvalidArgumentException("prompt '{$this->name}' needs the variable '$name'");
            }
            $value = $variables[$name];
            if (!is_string($value)) {
                throw new InvalidArgumentException("$name must be a string, " . get_debug_type($value) . ' given');
            }

            return $value;
        }, $this->text);
    }

    /**
     * The version of `$key`: the same in every ctxflow SDK, to the bit.
     *
     * @param array{seed: string, variants: non-empty-list<array{version: int, weight: int, text: string}>} $answer
     *   the variants in ascending version, their weights sum 100
     * @return array{int, string}
     */
    private static function assign(array $answer, string $key): array
    {
        $input = $answer['seed'] . ':' . $key;
        if (!mb_check_encoding($input, 'UTF-8')) {
            // U+FFFD for what is not UTF-8, one for an encoded surrogate, as in the other SDKs.
            $scrubbed = json_decode((string) json_encode($input, JSON_INVALID_UTF8_SUBSTITUTE));
            $input = is_string($scrubbed) ? $scrubbed : $input;
        }
        $bucket = hexdec(substr(hash('sha256', $input), 0, 8)) % self::BUCKETS;
        $total = 0;
        foreach ($answer['variants'] as $variant) {
            $total += $variant['weight'];
            if ($total > $bucket) {
                break;
            }
        }

        return [$variant['version'], $variant['text']];
    }
}
