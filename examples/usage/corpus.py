"""A tiny deterministic knowledge base and the retrieval span it produces (no network, no model)."""

import json
from dataclasses import dataclass

import ctxflow_otel
import ctxflow_semconv as sc
from opentelemetry import trace

tracer = trace.get_tracer("ctxflow.example.usage")


@dataclass(frozen=True)
class Chunk:
    """One chunk of the index: its id, its source document and its text."""

    chunk_id: str
    source_id: str
    source_version: str
    text: str


CHUNKS = (
    Chunk(
        "refund-policy#0",
        "kb/refund-policy",
        "v2",
        "Refunds are accepted within 30 days of purchase with the original receipt. "
        "Refunds are issued to the original payment method.",
    ),
    Chunk(
        "shipping#0",
        "kb/shipping",
        "v3",
        "Standard shipping takes three to five business days within the country. "
        "Express shipping takes one to two business days.",
    ),
    Chunk(
        "warranty#0",
        "kb/warranty",
        "v1",
        "The warranty covers manufacturing defects for twelve months from the delivery date.",
    ),
)


def retrieve(query: str, limit: int = 3) -> list[Chunk]:
    """The `limit` chunks that share most words with `query` (a stand-in for a vector search)."""
    words = set(query.lower().replace("?", "").split())
    ranked = sorted(CHUNKS, key=lambda c: -len(words & set(c.text.lower().split())))
    return ranked[:limit]


def retrieval_span(query: str) -> list[Chunk]:
    """Run `retrieve` inside a RETRIEVER span with the OpenInference document attributes."""
    with tracer.start_as_current_span(sc.RETRIEVAL_SPAN) as span:
        span.set_attribute("openinference.span.kind", "RETRIEVER")
        span.set_attribute("input.value", query)
        found = retrieve(query)
        for i, chunk in enumerate(found):
            meta_keys = {sc.SOURCE_ID: chunk.source_id, sc.SOURCE_VERSION: chunk.source_version}
            digest = ctxflow_otel.source_hash(chunk.text)  # HMAC with a key; None: custody, no key
            if digest is not None:
                meta_keys[sc.SOURCE_HASH] = digest
            meta = json.dumps(meta_keys)
            span.set_attribute(sc.RETRIEVAL_DOC_ID_FMT.format(i=i), chunk.chunk_id)
            span.set_attribute(f"retrieval.documents.{i}.document.content", chunk.text)
            span.set_attribute(sc.RETRIEVAL_DOC_SCORE_FMT.format(i=i), round(0.9 - i / 10, 2))
            span.set_attribute(sc.RETRIEVAL_DOC_METADATA_FMT.format(i=i), meta)
        return found
