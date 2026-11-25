"""Custody of document ids: pseudonyms in place, the marker, one id rule on every path."""

import json

from ctxflow_otel.custody import redact_span
from ctxflow_otel.retrieval import item_identity
from ctxflow_otel.text import Hashing, as_id, id_hash
from ctxflow_semconv import (
    CHUNKS_IDS,
    CUSTODY_HASHES,
    CUSTODY_IDS,
    RETRIEVAL_ITEM_HASHES,
    RETRIEVAL_ITEM_IDS,
    RETRIEVAL_ITEM_VERIFIABLE,
    USAGE_CHUNK_IDS,
)
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import SpanContext, TraceFlags
from opentelemetry.util.types import AnyValue

KEY = b"customer-key"


def _span(attributes: dict[str, AnyValue], events: list[Event] | None = None) -> ReadableSpan:
    return ReadableSpan(
        name="retrieval",
        context=SpanContext(1, 2, False, TraceFlags(1)),
        attributes=attributes,
        events=events or [],
        start_time=1,
        end_time=2,
    )


def test_openllmetry_event_ids_are_pseudonymized_and_the_span_is_marked() -> None:
    """`db.query.result.id` on an event: the pseudonym with a key, nothing without one."""
    event = Event(
        "db.query.result", {"db.query.result.id": "doc-1", "db.query.result.distance": 0.1}
    )
    with_key = redact_span(_span({}, [event]), KEY)
    assert with_key.events[0].attributes == {
        "db.query.result.id": id_hash("doc-1", KEY),
        "db.query.result.distance": 0.1,
    }
    assert (with_key.attributes or {})[CUSTODY_IDS] == "hmac"
    without = redact_span(_span({}, [event]), None)
    assert without.events[0].attributes == {"db.query.result.distance": 0.1}
    assert CUSTODY_IDS not in (without.attributes or {})


def test_one_id_rule_on_every_path() -> None:
    """Integers are their digits, spaces are kept, booleans are no id: custody == identity."""
    attrs: dict[str, AnyValue] = {
        "retrieval.documents.0.document.id": 42,
        "retrieval.documents.1.document.id": " padded ",
        "retrieval.documents.2.document.id": True,
    }
    exported = redact_span(_span(attrs), KEY).attributes or {}
    assert exported["retrieval.documents.0.document.id"] == id_hash("42", KEY)
    assert exported["retrieval.documents.1.document.id"] == id_hash(" padded ", KEY)
    assert "retrieval.documents.2.document.id" not in exported
    identity = item_identity(attrs, Hashing(KEY, custody=True))
    assert identity[RETRIEVAL_ITEM_IDS] == [id_hash("42", KEY), id_hash(" padded ", KEY), ""]
    assert as_id(True) == "" and as_id(1.5) == "" and as_id(" x ") == " x "


def test_without_a_key_the_items_are_listed_but_not_verifiable() -> None:
    """With custody: one entry per document, every id empty, no text hashes."""
    attrs: dict[str, AnyValue] = {
        "retrieval.documents.0.document.id": "a",
        "retrieval.documents.0.document.content": "text",
        "retrieval.documents.1.document.score": 0.5,
    }
    identity = item_identity(attrs, Hashing(None, custody=True))
    assert identity[RETRIEVAL_ITEM_IDS] == ["", ""]
    assert identity[RETRIEVAL_ITEM_VERIFIABLE] == [False, False]
    assert RETRIEVAL_ITEM_HASHES not in identity


def test_metadata_json_never_keeps_chunk_id_keys() -> None:
    """The metadata allow-list lets C1 keys through, not the keys that hold chunk ids."""
    metadata = json.dumps(
        {"ctxflow.source_id": "kb/a.md", CHUNKS_IDS: ["raw"], USAGE_CHUNK_IDS: ["raw"]}
    )
    out = redact_span(_span({"retrieval.documents.0.document.metadata": metadata}), KEY)
    kept = json.loads(str((out.attributes or {})["retrieval.documents.0.document.metadata"]))
    assert kept == {"ctxflow.source_id": "kb/a.md"}


def test_an_incoming_marker_is_removed_and_only_a_real_replacement_sets_it() -> None:
    """A span that claims `ctxflow.custody.ids` without keyed ids does not keep the claim."""
    forged = _span({CUSTODY_IDS: "hmac", "retrieval.documents.0.document.id": "raw"})
    unkeyed = redact_span(forged, None).attributes or {}
    assert CUSTODY_IDS not in unkeyed and "retrieval.documents.0.document.id" not in unkeyed
    # With the key only the keyed-hashes marker is set: no id was replaced.
    assert (redact_span(_span({CUSTODY_IDS: "hmac"}), KEY).attributes or {}) == {
        CUSTODY_HASHES: "hmac"
    }
    metadata = json.dumps({"ctxflow.source_id": "a", CUSTODY_IDS: "hmac"})
    out = redact_span(_span({"retrieval.documents.0.document.metadata": metadata}), KEY)
    kept = json.loads(str((out.attributes or {})["retrieval.documents.0.document.metadata"]))
    assert kept == {"ctxflow.source_id": "a"}
