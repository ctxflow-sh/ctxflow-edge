/**
 * `ctxflow.source_modified_at`: when the document read by an `ingest.parse` span changed in its
 * source system.
 */
import { context, createContextKey, type Attributes } from "@opentelemetry/api";
import { SOURCE_MODIFIED_AT } from "@ctxflow/semconv";
import { warnOnce } from "./active-span.js";
import { pyTrim } from "./config.js";

/** Process-local context key of the value of the enclosing `sourceModifiedAt()` block, as given. */
export const SOURCE_MODIFIED_AT_CONTEXT_KEY = createContextKey(SOURCE_MODIFIED_AT);

const RFC3339 =
  /^(\d{4})-(\d{2})-(\d{2})T([01]\d|2[0-3]):([0-5]\d):([0-5]\d)(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;

function daysInMonth(year: number, month: number): number {
  if (month === 2) return year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0) ? 29 : 28;
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/** RFC 3339 years have four digits, and there is no year 0 (as in Python). */
function isYear(year: number): boolean {
  return year >= 1 && year <= 9999; // false for NaN, the year of an invalid Date
}

/** `value` as RFC 3339 with offset, if it is a valid `Date` or such a string, else `undefined`. */
function rfc3339(value: unknown): string | undefined {
  if (value instanceof Date) {
    return isYear(value.getUTCFullYear()) ? value.toISOString() : undefined;
  }
  if (typeof value !== "string") return undefined;
  const text = pyTrim(value).toUpperCase();
  const match = RFC3339.exec(text);
  if (match === null) return undefined;
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const exists =
    isYear(year) && month >= 1 && month <= 12 && day >= 1 && day <= daysInMonth(year, month);
  return exists ? text : undefined;
}

/**
 * The `ctxflow.source_modified_at` attribute of `value`, for a span you write yourself: a valid
 * `Date` or an RFC 3339 string with offset. `{}` when it is `null` or `undefined` (not known), and
 * when it cannot be used, with one warning per process.
 */
export function sourceModifiedAtAttributes(value: unknown): Attributes {
  if (value === null || value === undefined) return {};
  const moment = rfc3339(value);
  if (moment !== undefined) return { [SOURCE_MODIFIED_AT]: moment };
  warnOnce(
    SOURCE_MODIFIED_AT,
    `ctxflow: ignoring ${SOURCE_MODIFIED_AT} (${typeof value}): the value cannot be used (expected a valid Date or a string like 2026-01-02T03:04:05Z)`,
  );
  return {};
}

/**
 * Say when the document read inside `fn` changed in its source system: every `ingest.parse` span
 * started inside carries it, so wrap the read of ONE document. `null` or `undefined`: not known.
 * Returns what `fn` returns.
 */
export function sourceModifiedAt<T>(value: unknown, fn: () => T): T {
  return context.with(context.active().setValue(SOURCE_MODIFIED_AT_CONTEXT_KEY, value), fn);
}
