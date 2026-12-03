<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use InvalidArgumentException;
use OpenTelemetry\API\Baggage\Baggage;
use OpenTelemetry\Context\Context;
use OpenTelemetry\Context\ScopeInterface;

/** Puts the pipeline id, name and parent in the baggage for a block of code (sdk-spec 4.8). */
final class Pipeline
{
    /**
     * Open a scope with the pipeline in the baggage; the caller MUST `detach()` it (use `finally`).
     * The parent is `$parent` if given, else the pipeline id of the current baggage when it is another one,
     * else none. The same id reopens that pipeline: it keeps its parent and name unless they are passed. The
     * name is kept only with the same id. It is a job name (low cardinality), never user text: it travels in
     * the baggage.
     *
     * @throws InvalidArgumentException on a bad value; the message starts with the argument name
     */
    public static function start(string $pipelineId, ?string $name = null, ?string $parent = null): ScopeInterface
    {
        $id = Conversation::text('pipelineId', $pipelineId);
        $checkedName = $name === null ? null : Conversation::text('name', $name);
        $checkedParent = $parent === null ? null : Conversation::text('parent', $parent);
        if ($checkedParent === $id) {
            throw new InvalidArgumentException('parent must differ from pipelineId');
        }
        $current = Baggage::getCurrent();
        $previous = $current->getValue(Semconv::PIPELINE_ID);
        $same = $previous === $id;
        $builder = $current->toBuilder()->set(Semconv::PIPELINE_ID, $id);
        if ($checkedName !== null) {
            $builder->set(Semconv::PIPELINE_NAME, $checkedName);
        } elseif (!$same) {
            $builder->remove(Semconv::PIPELINE_NAME);
        }
        if ($checkedParent !== null) {
            $builder->set(Semconv::PIPELINE_PARENT_ID, $checkedParent);
        } elseif (!$same && is_string($previous)) {
            $builder->set(Semconv::PIPELINE_PARENT_ID, $previous);
        } elseif (!$same) {
            $builder->remove(Semconv::PIPELINE_PARENT_ID);
        }

        return $builder->build()->storeInContext(Context::getCurrent())->activate();
    }
}
