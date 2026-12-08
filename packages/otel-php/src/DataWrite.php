<?php

declare(strict_types=1);

namespace Ctxflow\Otel;

use Ctxflow\Semconv\Semconv;
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\SpanKind;
use OpenTelemetry\API\Trace\StatusCode;

/**
 * Record writes (C7): which records an app or an ETL wrote, with their new versions, never their
 * content (sdk-spec 4.6). The same rules as the Python `data_write`, checked by `data-write.json`.
 */
final class DataWrite
{
    /**
     * The C7 attributes of a write of the records `$ids` of `$source`, with their new `$versions`.
     *
     * Ids and versions keep their positions (see `DataRead::ids()`) and versions are never padded.
     * `[]` if `$source` is empty.
     *
     * @param mixed $source table or endpoint template, a non-empty string
     * @param mixed $ids list of string|int ids
     * @param mixed $versions list of string|int versions, same order as the ids, or null
     * @return array<non-empty-string, string|list<string>>
     */
    public static function attributes(mixed $source, mixed $ids, mixed $versions = null): array
    {
        if (!is_string($source) || $source === '') {
            return [];
        }
        $attributes = [
            Semconv::DATA_SOURCE => $source,
            Semconv::DATA_OPERATION => Semconv::DATA_OPERATION_WRITE,
            Semconv::DATA_RECORD_IDS => DataRead::ids($ids),
        ];
        if ($versions !== null) {
            $attributes[Semconv::DATA_RECORD_VERSIONS] = DataRead::ids($versions);
        }

        return $attributes;
    }

    /**
     * Run `$block` inside a `data.write` span with `attributes(...)`. Call it after the write, with the
     * new versions. Inside a pipeline block the span also carries `ctxflow.pipeline.id`. An exception in the block marks the span as an error and is rethrown.
     *
     * @template T
     * @param callable(): T $block
     * @param mixed $source see `attributes()`
     * @param mixed $ids
     * @param mixed $versions
     * @return T
     */
    public static function span(callable $block, mixed $source, mixed $ids, mixed $versions = null): mixed
    {
        $attributes = self::attributes($source, $ids, $versions);
        $pipelineId = IdentityProcessor::currentPipelineId();
        if ($pipelineId !== null) {
            $attributes[Semconv::PIPELINE_ID] = $pipelineId;
        }
        $span = Globals::tracerProvider()->getTracer(Ctxflow::DISTRO_NAME)
            ->spanBuilder(Semconv::DATA_WRITE_SPAN)
            ->setSpanKind(SpanKind::KIND_INTERNAL)
            ->setAttributes($attributes)
            ->startSpan();
        $scope = $span->activate();
        try {
            return $block();
        } catch (\Throwable $e) {
            $span->setAttribute('error.type', $e::class);
            $span->recordException($e);
            $span->setStatus(StatusCode::STATUS_ERROR, $e->getMessage());
            throw $e;
        } finally {
            $scope->detach();
            $span->end();
        }
    }
}
