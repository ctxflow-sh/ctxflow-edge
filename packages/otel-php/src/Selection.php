<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use InvalidArgumentException;

/**
 * A step that receives items and passes on some of them (a reranker, a filter, a cut to a token budget), as a
 * `retrieval.select` span: `ctxflow.tool.kind` `select`, `ctxflow.selection.name`, the ids, text hashes, scores and
 * source keys of what it received (`ctxflow.selection.input_*`) and of what it passed on (`ctxflow.retrieval.item_*`).
 *
 * An item is an array or an object with `node_id`, `nodeId`, `id_` or `id`, or a string or int that is the id;
 * `$key` gives the id instead. The score is `score`. The text (`text`, `content`, `pageContent`, `page_content`) is
 * only hashed, never sent. An exception of the block marks the span and propagates unchanged, with no item ids.
 */
final class Selection
{
    private function __construct() {}

    /**
     * Wrap a step that receives a list as its first argument and returns the items it passes on: each call of the
     * returned closure is one span. It takes the arguments of `$block` (by value) and returns what `$block` returns
     * (PHP cannot state the signature of `$block` on the closure, so static analysis sees `mixed`).
     * Scalar arguments are converted as in a call from a non-strict file, also when the caller is strict.
     *
     * @param string $name name of the step, non-empty, trimmed, at most 256 characters
     * @param string|null $reason short label of why the step leaves items out: `ctxflow.selection.reason`
     * @param string|null $source the data source the items are records of: `ctxflow.data.source`
     * @param (callable(mixed): mixed)|null $key the id of an item
     * @return \Closure(mixed...): mixed
     * @throws InvalidArgumentException on a bad `$name`, `$reason` or `$source`
     */
    public static function wrap(
        callable $block,
        string $name,
        ?string $reason = null,
        ?string $source = null,
        ?callable $key = null,
    ): \Closure {
        self::check($name, $reason, $source);

        return static function (mixed ...$args) use ($block, $name, $reason, $source, $key): mixed {
            $step = SelectionStep::open($name, self::firstArgument($block, $args), $reason, $source, $key);

            return SpanBlock::run($step->span(), static function () use ($block, $args, $step): mixed {
                $result = self::call($block, $args);
                $step->keep($result);
                $step->finish();

                return $result;
            });
        };
    }

    /**
     * Run `$block(SelectionStep $step)` as a selection step over `$items`, for a step that is not one call: the block
     * says what it passes on with `$step->keep(...)`; without it no item ids are sent. Returns what `$block` returns.
     *
     * @template T
     * @param callable(SelectionStep): T $block
     * @param mixed $items list of what the step receives
     * @param (callable(mixed): mixed)|null $key see `wrap()`
     * @return T
     * @throws InvalidArgumentException on a bad `$name`, `$reason` or `$source`
     */
    public static function span(
        callable $block,
        string $name,
        mixed $items,
        ?string $reason = null,
        ?string $source = null,
        ?callable $key = null,
    ): mixed {
        self::check($name, $reason, $source);
        $step = SelectionStep::open($name, $items, $reason, $source, $key);

        return SpanBlock::run($step->span(), static function () use ($block, $step): mixed {
            $result = $block($step);
            $step->finish();

            return $result;
        });
    }

    private static function check(string $name, ?string $reason, ?string $source): void
    {
        Conversation::text('name', $name);
        if ($reason !== null) {
            Conversation::text('reason', $reason);
        }
        if ($source !== null) {
            Conversation::text('source', $source);
        }
    }

    /**
     * Call `$block` from an internal function, so that scalar arguments are converted as in a non-strict call: this
     * file is strict, and a direct call from here would reject what the caller's file may accept.
     *
     * @param array<mixed> $args
     */
    private static function call(callable $block, array $args): mixed
    {
        // By reference, so that a block with a by-reference parameter binds as it does when spread.
        $references = [];
        foreach (array_keys($args) as $position) {
            $references[$position] = &$args[$position];
        }

        return (new \ReflectionFunction($block(...)))->invokeArgs($references);
    }

    /**
     * The first argument of the call, also when it was passed by name or left to its default.
     *
     * @param array<mixed> $args
     */
    private static function firstArgument(callable $block, array $args): mixed
    {
        if (array_key_exists(0, $args)) {
            return $args[0];
        }
        try {
            $first = (new \ReflectionFunction($block(...)))->getParameters()[0] ?? null;
            if ($first === null) {
                return null;
            }
            if (array_key_exists($first->getName(), $args)) {
                return $args[$first->getName()];
            }

            // Evaluates the default, which can run code of the app and fail.
            return $first->isDefaultValueAvailable() ? $first->getDefaultValue() : null;
        } catch (\Throwable) {
            return null;
        }
    }
}
