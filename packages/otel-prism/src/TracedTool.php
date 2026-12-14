<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\Prism;

use Closure;
use Prism\Prism\Contracts\Schema;
use Prism\Prism\Tool;
use Prism\Prism\ValueObjects\ToolError;
use Prism\Prism\ValueObjects\ToolOutput;
use Throwable;

/**
 * A Prism tool that runs the tool of the app inside an `execute_tool` span (see `ToolRecorder`). Prism calls
 * `handle()` of the tool of the request, so this decorator is a `Tool` that forwards what a provider reads
 * (name, schema, options) to the tool it wraps. An exception of the tool goes through unchanged.
 *
 * @internal
 */
final class TracedTool extends Tool
{
    public function __construct(private readonly Tool $inner, private readonly ToolRecorder $recorder)
    {
        parent::__construct();
    }

    public function handle(...$args): string|ToolOutput|ToolError
    {
        $run = Guard::run(fn(): ToolRun => $this->recorder->start($this->inner, $args));
        try {
            $output = $this->inner->handle(...$args);
        } catch (Throwable $e) {
            if ($run !== null) {
                Guard::run(fn() => $this->recorder->fail($run, $e));
            }
            throw $e;
        }
        if ($run !== null) {
            Guard::run(fn() => $this->recorder->finish($run, $output));
        }

        return $output;
    }

    public function name(): string
    {
        return $this->inner->name();
    }

    public function description(): string
    {
        return $this->inner->description();
    }

    public function hasParameters(): bool
    {
        return $this->inner->hasParameters();
    }

    /** @return array<string, Schema> */
    public function parameters(): array
    {
        return $this->inner->parameters();
    }

    /** @return array<int, string> */
    public function requiredParameters(): array
    {
        return $this->inner->requiredParameters();
    }

    /** @return array<string, mixed> */
    public function parametersAsArray(): array
    {
        return $this->inner->parametersAsArray();
    }

    public function failedHandler(): false|Closure|null
    {
        return $this->inner->failedHandler();
    }

    public function isConcurrent(): bool
    {
        return $this->inner->isConcurrent();
    }

    public function providerOptions(?string $valuePath = null): mixed
    {
        return $this->inner->providerOptions($valuePath);
    }
}
