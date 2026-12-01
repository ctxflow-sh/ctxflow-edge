/** Record reads (C7): which records a tool returned, never their content (docs/sdk-spec.md, section 4.5). */
import { trace, type AnyValue } from "@opentelemetry/api";
import {
  DATA_KIND,
  DATA_RECORD_IDS,
  DATA_RECORD_VERSIONS,
  DATA_ROW_COUNT,
  DATA_SOURCE,
  DATA_STATUS,
  DATA_TRUNCATED,
  DataKind,
  DataStatus,
  SOURCE_TITLE,
} from "@ctxflow/semconv";
import { pyTrim } from "./config.js";
import { MAX_VALUE_LENGTH, codePointLength } from "./identity.js";

export interface DataReadOptions {
  status?: DataStatus;
  rowCount?: number;
  truncated?: boolean;
  /** Readable title of the record, set as `ctxflow.source_title` (1 to 256 characters once trimmed). */
  title?: string;
}

type IdLike = string | number | bigint;

const KINDS: readonly unknown[] = Object.values(DataKind);
const STATUSES: readonly unknown[] = Object.values(DataStatus);

/** An id as the app declares it: a string as it is, an integer as its decimal digits, anything else `""`. */
function asId(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "bigint") return value.toString();
  if (typeof value === "number" && Number.isSafeInteger(value)) return String(value);
  return "";
}

function asIds(values: unknown): string[] {
  return Array.isArray(values) ? values.map(asId) : [];
}

/**
 * The C7 attributes of a read of `source` that returned the records `ids` (same output as the
 * Python `data_read`). Ids and versions keep their positions: an entry that is not text or an
 * integer becomes `""`, and versions are never padded. `{}` if `source` is empty. An invalid
 * optional value is left out.
 */
export function dataRead(
  kind: DataKind,
  source: string,
  ids: readonly IdLike[],
  versions?: readonly IdLike[] | null,
  options: DataReadOptions = {},
): Record<string, AnyValue> {
  if (typeof source !== "string" || source === "") return {};
  const attrs: Record<string, AnyValue> = {};
  if (KINDS.includes(kind)) attrs[DATA_KIND] = kind;
  attrs[DATA_SOURCE] = source;
  attrs[DATA_RECORD_IDS] = asIds(ids);
  if (versions !== undefined && versions !== null) attrs[DATA_RECORD_VERSIONS] = asIds(versions);
  const { status, rowCount, truncated, title } = options;
  if (STATUSES.includes(status)) attrs[DATA_STATUS] = status;
  if (typeof rowCount === "number" && Number.isSafeInteger(rowCount) && rowCount >= 0)
    attrs[DATA_ROW_COUNT] = rowCount;
  if (typeof truncated === "boolean") attrs[DATA_TRUNCATED] = truncated;
  const clean = typeof title === "string" ? pyTrim(title) : "";
  if (clean !== "" && codePointLength(clean) <= MAX_VALUE_LENGTH) attrs[SOURCE_TITLE] = clean;
  return attrs;
}

/** Write `dataRead(...)` on the active span (call it inside the tool). No recording span, no effect. */
export function declareDataRead(
  kind: DataKind,
  source: string,
  ids: readonly IdLike[],
  versions?: readonly IdLike[] | null,
  options: DataReadOptions = {},
): void {
  const span = trace.getActiveSpan();
  if (span === undefined || !span.isRecording()) return;
  span.setAttributes(dataRead(kind, source, ids, versions, options));
}
