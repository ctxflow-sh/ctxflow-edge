/** Record writes (C7): which records an app or an ETL wrote, with their new versions, never their content (docs/sdk-spec.md, section 4.6). */
import { trace, type AnyValue, type Span } from "@opentelemetry/api";
import {
  DATA_OPERATION,
  DATA_RECORD_IDS,
  DATA_RECORD_VERSIONS,
  DATA_SOURCE,
  DATA_WRITE_SPAN,
  PIPELINE_ID,
  PIPELINE_NAME,
  PIPELINE_PARENT_ID,
  DataOperation,
} from "@ctxflow/semconv";
import { asIds, type IdLike } from "./data-read.js";
import { currentPipeline } from "./identity.js";
import { runInSpan } from "./span-block.js";
import { VERSION } from "./version.js";

/**
 * The C7 attributes of a write of the records `ids` of `source`, with their new `versions` (same
 * output as the Python `data_write`). Ids and versions keep their positions and versions are never
 * padded. `{}` if `source` is empty.
 */
export function dataWrite(
  source: string,
  ids: readonly IdLike[],
  versions?: readonly IdLike[] | null,
): Record<string, AnyValue> {
  if (typeof source !== "string" || source === "") return {};
  const attrs: Record<string, AnyValue> = {
    [DATA_SOURCE]: source,
    [DATA_OPERATION]: DataOperation.WRITE,
    [DATA_RECORD_IDS]: asIds(ids),
  };
  if (versions !== undefined && versions !== null) attrs[DATA_RECORD_VERSIONS] = asIds(versions);
  return attrs;
}

function pipelineAttributes(): Record<string, AnyValue> {
  const pipeline = currentPipeline();
  if (pipeline === undefined) return {};
  const attrs: Record<string, AnyValue> = { [PIPELINE_ID]: pipeline.id };
  if (pipeline.name !== undefined) attrs[PIPELINE_NAME] = pipeline.name;
  if (pipeline.parent !== undefined) attrs[PIPELINE_PARENT_ID] = pipeline.parent;
  return attrs;
}

/**
 * Run `block` inside a `data.write` span with `dataWrite(...)` as attributes. Call it after the
 * write, with the new versions. Inside a `pipeline()` block the span also carries the id, name and parent of that
 * pipeline. An error in the block marks the span and is rethrown. If `block` returns a promise, the span ends when it settles.
 */
export function dataWriteSpan<T>(
  source: string,
  ids: readonly IdLike[],
  versions: readonly IdLike[] | null | undefined,
  block: (span: Span) => T,
): T {
  const tracer = trace.getTracer("@ctxflow/otel", VERSION);
  return tracer.startActiveSpan(
    DATA_WRITE_SPAN,
    { attributes: { ...dataWrite(source, ids, versions), ...pipelineAttributes() } },
    (span) => runInSpan(span, block),
  );
}
