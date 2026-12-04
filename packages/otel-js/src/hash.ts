import { createHash } from "node:crypto";
import { NAMESPACE_NAME } from "@ctxflow/semconv";

// Chunk and document identity: the same rules as the Python SDK (`ctxflow_otel.text` and
// `ctxflow_otel.ingest.common`), pinned by the vectors `text-hash.json`, `source-hash.json`,
// `as-id.json`, `chunk-text-hashes.json` and `chunk-id.json`. Plain sha256, no key.
//
// Lone surrogates: Python encodes them (`surrogatepass`), Node hashes them as U+FFFD. A string that
// came from valid UTF-8 never holds one, so the hashes only differ for text that is already broken;
// the vectors have no such case.

// Unicode `White_Space`, as an explicit class: `\s` and `trim()` differ from
// Python's (both match U+FEFF; `\s` misses U+0085). Same set as Python.
const WHITE_SPACE =
  "\\u0009-\\u000d\\u0020\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const WHITE_SPACE_RUN = new RegExp(`[${WHITE_SPACE}]+`, "gu");

function sha256Hex(data: string | Uint8Array): string {
  return createHash("sha256").update(data).digest("hex");
}

/** Unicode NFC, every run of Unicode white space as one space, trimmed. Case is kept. */
export function normalizeText(text: string): string {
  return text.normalize("NFC").replace(WHITE_SPACE_RUN, " ").replace(/^ | $/g, "");
}

/** sha256 (hex) of the UTF-8 bytes of `normalizeText(text)`; `null` if nothing is left. */
export function textHash(text: string): string | null {
  const normalized = normalizeText(text);
  return normalized === "" ? null : sha256Hex(normalized);
}

/** Hash of a text for the data and action hashes: the same as `textHash`. */
export function contentHash(text: string): string | null {
  return textHash(text);
}

/**
 * A chunk id as the store holds it, the one rule on every path: no trimming. A string as it is, an
 * integer (a safe integer `number` or a `bigint`) as its decimal digits; anything else (a boolean,
 * a non-integer number, an array, a missing value) is no id: `""`.
 */
export function asId(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "bigint") return value.toString();
  if (typeof value === "number" && Number.isSafeInteger(value)) return String(value);
  return "";
}

/** `ctxflow.source_hash` of a document: plain sha256 (hex) of its bytes; a string as UTF-8. */
export function sourceHash(data: string | Uint8Array): string {
  return sha256Hex(data);
}

/** `textHash` of each chunk text as stored; `""` where there is none. */
export function chunkTextHashes(texts: Iterable<string | null | undefined>): string[] {
  return Array.from(texts, (text) => textHash(text ?? "") ?? "");
}

/** RFC 4122 UUID version 5 (sha1) of `name` in `namespace` (16 bytes); returns the 16 bytes. */
function uuid5Bytes(namespace: Uint8Array, name: string): Uint8Array {
  const digest = createHash("sha1").update(namespace).update(name, "utf8").digest();
  const bytes = Uint8Array.from(digest.subarray(0, 16));
  bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x50;
  bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80;
  return bytes;
}

function uuidString(bytes: Uint8Array): string {
  const hex = Buffer.from(bytes).toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

const UUID_NAMESPACE_DNS = Buffer.from("6ba7b8109dad11d180b400c04fd430c8", "hex");
// ADR-012: the namespace of the chunk ids is uuid5(NAMESPACE_DNS, "ctxflow").
const CHUNK_NAMESPACE = uuid5Bytes(UUID_NAMESPACE_DNS, NAMESPACE_NAME);

/**
 * Deterministic chunk id (C2): uuid5 of the chunk's coordinates, as a string (same output as the
 * Python `chunk_id`). `ordinal` is `<doc_id>:<i>` or a plain per-source position; a bigint is its
 * decimal digits, and so is a number that is a safe integer. Any other number (a fraction, `NaN`,
 * or an integer too large to be exact) throws a `TypeError`: pass it as a string or a bigint.
 */
export function chunkId(
  sourceId: string,
  sourceVersion: string,
  chunkerVersion: string,
  ordinal: string | number | bigint,
): string {
  if (typeof ordinal === "number" && !Number.isSafeInteger(ordinal)) {
    throw new TypeError("ordinal must be a safe integer, a string or a bigint");
  }
  const name = `${sourceId}|${sourceVersion}|${chunkerVersion}|${String(ordinal)}`;
  return uuidString(uuid5Bytes(CHUNK_NAMESPACE, name));
}
