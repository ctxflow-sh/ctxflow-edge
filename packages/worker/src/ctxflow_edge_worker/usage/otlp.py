"""Decode OTLP/HTTP trace requests (protobuf or JSON, optionally gzip) into `RawSpan`s."""

import json
import zlib
from typing import Final

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

from ctxflow_edge_worker.usage.extract import RawSpan

__all__ = ["DecodeFailure", "decode_request", "inflate"]

_JSON_SCALARS: Final = ("stringValue", "boolValue", "doubleValue")
_PARENT_IS_REMOTE: Final = 0x200  # SpanFlags.SPAN_FLAGS_PARENT_IS_REMOTE_MASK (OTLP)


class DecodeFailure(ValueError):
    """The body is not a valid OTLP trace request (or is too large once decompressed)."""


def inflate(body: bytes, encoding: str | None, max_bytes: int) -> bytes:
    """Decompress `body` for `Content-Encoding` gzip (or none), refusing more than `max_bytes`."""
    if encoding in (None, "", "identity"):
        return body
    if encoding != "gzip":
        raise DecodeFailure(f"unsupported content-encoding {encoding}")
    try:
        out = zlib.decompressobj(wbits=31).decompress(body, max_bytes + 1)
    except zlib.error as exc:
        raise DecodeFailure("invalid gzip body") from exc
    if len(out) > max_bytes:
        raise DecodeFailure("body too large once decompressed")
    return out


def _proto_value(value: AnyValue) -> object:
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_proto_value(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _proto_value(kv.value) for kv in value.kvlist_value.values}
    if kind in ("string_value", "bool_value", "int_value", "double_value"):
        return getattr(value, kind)
    return None


def _proto_attrs(pairs: list[KeyValue]) -> dict[str, object]:
    return {kv.key: _proto_value(kv.value) for kv in pairs}


def _from_protobuf(body: bytes) -> list[RawSpan]:
    request = ExportTraceServiceRequest()
    try:
        request.ParseFromString(body)
    except DecodeError as exc:
        raise DecodeFailure("invalid protobuf body") from exc
    return [
        RawSpan(
            s.trace_id.hex(),
            s.span_id.hex(),
            s.parent_span_id.hex(),
            s.end_time_unix_nano,
            s.name,
            bool(s.flags & _PARENT_IS_REMOTE),
            _proto_attrs(list(s.attributes)),
        )
        for rs in request.resource_spans
        for ss in rs.scope_spans
        for s in ss.spans
    ]


def _json_value(value: object) -> object:
    if not isinstance(value, dict):
        return None
    for key in _JSON_SCALARS:
        if key in value:
            return value[key]
    if "intValue" in value:
        return int(value["intValue"])
    array, kvlist = value.get("arrayValue"), value.get("kvlistValue")
    if isinstance(array, dict):
        return [_json_value(v) for v in _as_list(array.get("values"))]
    if isinstance(kvlist, dict):
        return _json_attrs(kvlist.get("values"))
    return None


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _json_attrs(pairs: object) -> dict[str, object]:
    return {
        str(p["key"]): _json_value(p.get("value"))
        for p in _as_list(pairs)
        if isinstance(p, dict) and "key" in p
    }


def _json_span(raw: dict[str, object]) -> RawSpan:
    flags = int(str(raw.get("flags") or 0))
    return RawSpan(
        str(raw.get("traceId", "")).lower(),
        str(raw.get("spanId", "")).lower(),
        str(raw.get("parentSpanId", "")).lower(),
        int(str(raw.get("endTimeUnixNano", 0))),
        str(raw.get("name", "")),
        bool(flags & _PARENT_IS_REMOTE),
        _json_attrs(raw.get("attributes")),
    )


def _from_json(body: bytes) -> list[RawSpan]:
    try:
        doc = json.loads(body)
        return [
            _json_span(_as_dict(s))
            for rs in _as_list(_as_dict(doc).get("resourceSpans"))
            for ss in _as_list(_as_dict(rs).get("scopeSpans"))
            for s in _as_list(_as_dict(ss).get("spans"))
        ]
    except (ValueError, TypeError, RecursionError) as exc:
        raise DecodeFailure("invalid JSON body") from exc


def decode_request(body: bytes, content_type: str) -> list[RawSpan]:
    """Decode a (decompressed) OTLP/HTTP trace request. Spans without ids are skipped."""
    kind = content_type.partition(";")[0].strip().lower()
    if kind == "application/x-protobuf":
        spans = _from_protobuf(body)
    elif kind == "application/json":
        spans = _from_json(body)
    else:
        raise DecodeFailure(f"unsupported content-type {kind or 'none'}")
    return [s for s in spans if s.trace_id and s.span_id]
