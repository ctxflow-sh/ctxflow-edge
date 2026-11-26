"""Collector usage + id custody through the real binary: no raw chunk id leaves, usage ids match."""

import hashlib
import hmac
import json
import time

from _support import HMAC_KEY, Collector, attr, attrs_of
from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_otel.text import id_hash, keyed
from ctxflow_otel.usage.processor import UsageProcessor
from ctxflow_semconv import (
    CUSTODY_IDS,
    RETRIEVAL_ITEM_IDS,
    USAGE_CHUNK_IDS,
    USAGE_SCORES,
    USAGE_SPAN_NAME,
    USAGE_USED_CHUNK_IDS,
)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

ANSWER = "Refunds are accepted within 30 days of purchase. Standard shipping takes five days."
REFUND = "Refunds are accepted within 30 days of purchase with the original receipt."
SHIP = "Standard shipping takes three to five business days within the country."
RAW_IDS = ("kb/refund-policy#0", "kb/shipping#7", "kb/oi-only-reranked", "kb/genai-doc-1")


def pseudonym(chunk_id: str) -> str:
    """Independent pseudonym: `k:<key id>:` + HMAC-SHA256 of the id (ADR-014)."""
    key = HMAC_KEY.encode()
    kid = hmac.new(key, b"ctxflow.key-id.v1", hashlib.sha256).hexdigest()[:8]
    return f"k:{kid}:" + hmac.new(key, chunk_id.encode(), hashlib.sha256).hexdigest()


def span(
    trace: str, sid: str, parent: str, name: str, end: int, attrs: list[dict[str, object]]
) -> dict[str, object]:
    return {
        "traceId": trace,
        "spanId": sid,
        "parentSpanId": parent,
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(end - 100),
        "endTimeUnixNano": str(end),
        "attributes": attrs,
        "status": {},
    }


def array_attrs(span: Span) -> dict[str, list[object]]:
    """The array attributes of a span, as lists of their scalar values."""
    out: dict[str, list[object]] = {}
    for kv in span.attributes:
        if kv.value.WhichOneof("value") == "array_value":
            out[kv.key] = [
                v.string_value if v.WhichOneof("value") == "string_value" else v.double_value
                for v in kv.value.array_value.values
            ]
    return out


def all_spans(collector: Collector) -> list[Span]:
    """Every span the stub core received so far."""
    decoded = ExportTraceServiceRequest.FromString(collector.all_raw())
    return [s for rs in decoded.resource_spans for ss in rs.scope_spans for s in ss.spans]


def usage_spans(received: list[Span]) -> list[Span]:
    return [s for s in received if s.name == USAGE_SPAN_NAME]


def test_no_raw_chunk_id_leaves_and_usage_ids_are_pseudonyms(usage_collector: Collector) -> None:
    oi, genai = "11" * 16, "22" * 16
    docs = json.dumps([{"id": "kb/genai-doc-1", "content": REFUND}])
    spans = [
        span(oi, "a1" * 8, "", "agent.turn", 900, [attr("output.value", ANSWER)]),
        span(
            oi,
            "a2" * 8,
            "a1" * 8,
            "retrieval",
            400,
            [
                attr("openinference.span.kind", "RETRIEVER"),
                attr("retrieval.documents.0.document.id", "kb/refund-policy#0"),
                attr("retrieval.documents.0.document.content", REFUND),
                attr("retrieval.documents.1.document.id", "kb/shipping#7"),
                attr("retrieval.documents.1.document.content", SHIP),
                attr("reranker.output_documents.0.document.id", "kb/oi-only-reranked"),
            ],
        ),
        span(genai, "b1" * 8, "", "invoke_agent", 900, [attr("output.value", ANSWER)]),
        span(
            genai,
            "b2" * 8,
            "b1" * 8,
            "retrieval docs",
            400,
            [attr("gen_ai.operation.name", "retrieval"), attr("gen_ai.retrieval.documents", docs)],
        ),
    ]
    usage_collector.send(spans)
    # The usage spans come after settle (1 s) and idle (2 s); sweep everything the core received.
    end = time.monotonic() + 20
    received: list[Span] = []
    while time.monotonic() < end:
        received = all_spans(usage_collector)
        if len(usage_spans(received)) >= 2:
            break
        time.sleep(0.3)
    raw = usage_collector.all_raw()
    for chunk_id in RAW_IDS:
        assert chunk_id.encode() not in raw, chunk_id

    retrieval = next(s for s in received if s.name == "retrieval")
    doc_attrs = attrs_of(retrieval.attributes)
    assert doc_attrs["retrieval.documents.0.document.id"] == pseudonym("kb/refund-policy#0")
    assert doc_attrs["retrieval.documents.1.document.id"] == pseudonym("kb/shipping#7")
    assert doc_attrs["reranker.output_documents.0.document.id"] == pseudonym("kb/oi-only-reranked")

    by_trace = {s.trace_id.hex(): array_attrs(s) for s in usage_spans(received)}
    assert set(by_trace) == {oi, genai}
    oi_usage = by_trace[oi]
    assert oi_usage[USAGE_CHUNK_IDS] == [
        pseudonym("kb/refund-policy#0"),
        pseudonym("kb/shipping#7"),
    ]
    assert oi_usage[USAGE_USED_CHUNK_IDS] == [pseudonym("kb/refund-policy#0")]
    assert oi_usage[USAGE_SCORES] == [0.5455, 0.0909]
    genai_usage = by_trace[genai]
    assert genai_usage[USAGE_CHUNK_IDS] == [pseudonym("kb/genai-doc-1")]


def test_sdk_custody_on_trace_is_hashed_exactly_once(usage_collector: Collector) -> None:
    """A real SDK trace (custody on, with the key) through the binary: the document ids the SDK
    already pseudonymized are not hashed again, so they equal item_ids and the usage chunk_ids."""
    key = HMAC_KEY.encode()
    provider = TracerProvider()
    provider.add_span_processor(UsageProcessor(hmac_key=key, provider=provider))
    provider.add_span_processor(
        SimpleSpanProcessor(
            CustodySpanExporter(OTLPSpanExporter(endpoint=usage_collector.endpoint), key)
        )
    )
    tracer = provider.get_tracer("e2e")
    with (
        tracer.start_as_current_span("agent.turn", attributes={"output.value": ANSWER}) as root,
        tracer.start_as_current_span(
            "retrieval",
            attributes={
                "openinference.span.kind": "RETRIEVER",
                "retrieval.documents.0.document.id": "kb/refund-policy#0",
                "retrieval.documents.0.document.content": REFUND,
                "retrieval.documents.1.document.id": 7,
                "retrieval.documents.1.document.content": SHIP,
            },
        ),
    ):
        pass
    provider.force_flush()
    trace_id = f"{root.get_span_context().trace_id:032x}"
    expected = [id_hash("kb/refund-policy#0", key), id_hash("7", key)]

    end = time.monotonic() + 20
    received: list[Span] = []
    while time.monotonic() < end:
        received = all_spans(usage_collector)
        if any(s.trace_id.hex() == trace_id for s in usage_spans(received)):
            break
        time.sleep(0.3)
    retrieval = next(s for s in received if s.name == "retrieval" and s.trace_id.hex() == trace_id)
    attrs = attrs_of(retrieval.attributes)
    assert CUSTODY_IDS not in attrs  # keyed values carry the key id; no marker (ADR-014)
    assert attrs["retrieval.documents.0.document.id"] == expected[0]
    assert attrs["retrieval.documents.1.document.id"] == expected[1]
    assert array_attrs(retrieval)[RETRIEVAL_ITEM_IDS] == expected
    usage = next(s for s in usage_spans(received) if s.trace_id == retrieval.trace_id)
    assert array_attrs(usage)[USAGE_CHUNK_IDS] == expected
    raw = usage_collector.all_raw()
    for pseudonym_ in expected:
        # A second hashing would show up in the bytes (`id_hash` itself never hashes twice).
        double = keyed(key, hmac.new(key, str(pseudonym_).encode(), hashlib.sha256).hexdigest())
        assert double.encode() not in raw
