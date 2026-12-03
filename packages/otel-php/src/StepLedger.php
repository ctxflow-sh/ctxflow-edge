<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;

/**
 * The inputs of a step and the outputs declared so far, with the rules of identity (sdk-spec 4.8).
 *
 * @internal Used by `Step`; not part of the public API.
 */
final class StepLedger
{
    /** @var list<array{kind: string, id: string, hash: string, basis: string}> */
    private array $inputs = [];

    /** @var array<string, int> */
    private array $positions = [];

    /** @var array<int, array{ref: array{kind: string, id: string, hash: string, basis: string}, derived: list<int>|null}> */
    private array $outputs = [];

    /** @var array<string, int> */
    private array $outputPositions = [];

    /** @throws InvalidArgumentException */
    public function __construct(mixed $inputs)
    {
        foreach (self::values($inputs, 'inputs') as $value) {
            $ref = self::ref($value, 'inputs');
            $key = self::key($ref);
            $seen = $this->positions[$key] ?? null;
            if ($seen === null) {
                $this->positions[$key] = count($this->inputs);
                $this->inputs[] = $ref;
            } elseif ($this->inputs[$seen]['hash'] !== $ref['hash']) {
                throw new InvalidArgumentException('inputs has the same artifact twice with another hash');
            }
        }
    }

    /** @return list<array{kind: string, id: string, hash: string, basis: string}> */
    public function inputs(): array
    {
        return $this->inputs;
    }

    /** @return list<array{ref: array{kind: string, id: string, hash: string, basis: string}, derived: list<int>|null}> */
    public function outputs(): array
    {
        return array_values($this->outputs);
    }

    /**
     * Declare an output. A repeated output merges its derivation into the first one.
     *
     * @throws InvalidArgumentException
     */
    public function addOutput(mixed $value, mixed $derivedFrom): void
    {
        $ref = self::ref($value, 'value');
        $derived = $this->derive($derivedFrom);
        $key = self::key($ref);
        $seen = $this->outputPositions[$key] ?? null;
        if ($seen === null) {
            $this->outputPositions[$key] = count($this->outputs);
            $this->outputs[] = ['ref' => $ref, 'derived' => $derived];

            return;
        }
        if ($this->outputs[$seen]['ref']['hash'] !== $ref['hash']) {
            throw new InvalidArgumentException('value is the same artifact as an output with another hash');
        }
        $known = $this->outputs[$seen]['derived'];
        $this->outputs[$seen]['derived'] = $known === null || $derived === null
            ? null
            : [...$known, ...array_values(array_diff($derived, $known))];
    }

    /**
     * The `[id, basis]` of a plain value; the message of the exception starts with `$name`.
     *
     * @return array{string, string}
     * @throws InvalidArgumentException
     */
    public static function plain(mixed $value, string $name): array
    {
        if (is_int($value)) {
            return [(string) $value, Semconv::ARTIFACT_BASIS_VALUE];
        }
        if ($value instanceof Bytes) {
            if ($value->raw === '') {
                throw new InvalidArgumentException("$name is empty bytes");
            }

            return [Hash::sourceHash($value->raw), Semconv::ARTIFACT_BASIS_VALUE_HASH];
        }
        if (!is_string($value)) {
            throw new InvalidArgumentException("$name must be text, an integer or bytes");
        }
        if ($value === '' || !mb_check_encoding($value, 'UTF-8')) {
            throw new InvalidArgumentException("$name is " . ($value === '' ? 'empty text' : 'text that is not valid UTF-8 (wrap bytes in Bytes)'));
        }
        if (Text::length($value) <= IdentityProcessor::MAX_LENGTH) {
            return [$value, Semconv::ARTIFACT_BASIS_VALUE];
        }
        $digest = Hash::contentHash($value);
        if ($digest === null) {
            throw new InvalidArgumentException("$name is text with nothing left after normalization");
        }

        return [$digest, Semconv::ARTIFACT_BASIS_VALUE_HASH];
    }

    /** @return list<int>|null */
    private function derive(mixed $derivedFrom): ?array
    {
        if ($derivedFrom === null) {
            return null;
        }
        $values = self::values($derivedFrom, 'derived_from');
        if ($values === []) {
            throw new InvalidArgumentException('derived_from is empty: pass null to derive from every input');
        }
        $positions = [];
        foreach ($values as $value) {
            $position = $this->positions[self::key(self::ref($value, 'derived_from'))] ?? null;
            if ($position === null) {
                throw new InvalidArgumentException('derived_from names a value that is not an input of the step');
            }
            if (!in_array($position, $positions, true)) {
                $positions[] = $position;
            }
        }

        return $positions;
    }

    /** @return list<mixed> */
    private static function values(mixed $value, string $name): array
    {
        if (!is_iterable($value)) {
            throw new InvalidArgumentException("$name must be a list");
        }

        return array_values(is_array($value) ? $value : iterator_to_array($value, false));
    }

    /** @return array{kind: string, id: string, hash: string, basis: string} */
    private static function ref(mixed $value, string $name): array
    {
        if ($value instanceof Artifact) {
            return ['kind' => $value->kind, 'id' => $value->id, 'hash' => $value->hash ?? '', 'basis' => Semconv::ARTIFACT_BASIS_DECLARED];
        }
        [$id, $basis] = self::plain($value, $name);

        return ['kind' => '', 'id' => $id, 'hash' => '', 'basis' => $basis];
    }

    /** @param array{kind: string, id: string, hash: string, basis: string} $ref */
    private static function key(array $ref): string
    {
        return 'k:' . $ref['kind'] . "\0" . $ref['id'];
    }
}
