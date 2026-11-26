"""Usage conformance vectors (ctxflow-semconv) against the SDK: scoring, turns and text hash.

The vectors are shared with the collector processor (Go) and other SDKs. Each case passes through
the pure functions and, when a real SDK turn can show it, through the real `UsageProcessor`.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from ctxflow_otel import source_hash
from ctxflow_otel.ingest.common import chunk_id
from ctxflow_otel.text import Hashing, id_hash, key_id, normalize_text, text_hash
from ctxflow_otel.usage.evaluate import evaluate_records, find_root
from ctxflow_otel.usage.extract import RawSpan, extract
from ctxflow_otel.usage.processor import UsageProcessor
from ctxflow_otel.usage.score import METHOD, score_items
from ctxflow_semconv import (
    USAGE_CHUNK_IDS,
    USAGE_COMPLETE,
    USAGE_EXPECTED_RETRIEVALS,
    USAGE_FOUND_RETRIEVALS,
    USAGE_METHOD,
    USAGE_SCORES,
    USAGE_SPAN_NAME,
    USAGE_THRESHOLD,
    USAGE_USED_CHUNK_IDS,
    conformance_vectors,
)
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanContext, TraceFlags

Case = dict[str, Any]
TRACE = "0af7651916cd43dd8448eb211c80319c"
KEY = b"customer-key"
FLAGS = TraceFlags(1)


def _cases(name: str) -> list[Case]:
    data = json.loads(conformance_vectors(name).read_text(encoding="utf-8"))
    assert isinstance(data["cases"], list)
    return data["cases"]


def _ids(cases: list[Case]) -> list[str]:
    return [c.get("name") or repr(c["text"])[:40] for c in cases]


SCORE = _cases("usage-score.json")
TURNS = _cases("usage-turns.json")
TEXTS = _cases("text-hash.json")
TEXT_KEY = json.loads(conformance_vectors("text-hash.json").read_text(encoding="utf-8"))[
    "key"
].encode()


def test_vectors_declare_the_method() -> None:
    """The files name the method the SDK implements."""
    for name in ("usage-score.json", "usage-turns.json"):
        assert json.loads(conformance_vectors(name).read_text(encoding="utf-8"))["method"] == METHOD


@pytest.mark.parametrize("case", SCORE, ids=_ids(SCORE))
def test_score_vectors(case: Case) -> None:
    """Per-item score and `used` match the vector."""
    scored = score_items(
        case["answer"],
        [(i["id"], i["text"]) for i in case["items"]],
        case.get("threshold", 0.2),
    )
    assert [(s.item_id, s.score, s.used) for s in scored] == [
        (e["id"], e["score"], e["used"]) for e in case["expected"]
    ]


def _raw(case: Case) -> list[RawSpan]:
    return [
        RawSpan(
            TRACE,
            s["span_id"],
            s["parent_id"],
            s["end_ns"],
            s["name"],
            bool(s.get("remote_parent", False)),
            s["attributes"],
        )
        for s in case["spans"]
    ]


@pytest.mark.parametrize("case", TURNS, ids=_ids(TURNS))
def test_turn_vectors(case: Case) -> None:
    """Spans -> answer, items, scores and completeness of the turn match the vector."""
    records = [extract(r, True, frozenset(case.get("retrieval_tools", []))) for r in _raw(case)]
    usage = evaluate_records(
        TRACE,
        records,
        find_root(records),
        case.get("threshold", 0.2),
        case.get("truncated", False),
    )
    expected = case["expected"]
    if expected is None:
        assert usage is None
        return
    assert usage is not None
    assert usage.parent_span_id == expected["parent_span_id"]
    assert [i.item_id for i in usage.items] == expected["chunk_ids"]
    assert [i.score for i in usage.items] == expected["scores"]
    assert [i.item_id for i in usage.items if i.used] == expected["used_chunk_ids"]
    assert usage.threshold == expected["threshold"]
    assert usage.complete is expected["complete"]
    assert usage.expected_retrievals == expected["expected_retrievals"]
    assert usage.found_retrievals == expected["found_retrievals"]
    assert (usage.identity.session_id, usage.identity.user_id, usage.identity.turn) == (
        expected["session_id"],
        expected["user_id"],
        expected["turn"],
    )


def _readable(span: Case) -> ReadableSpan:
    """A finished SDK span with the ids and attributes of the vector span."""
    trace_id = int(TRACE, 16)
    parent = (
        SpanContext(trace_id, int(span["parent_id"], 16), bool(span.get("remote_parent")), FLAGS)
        if span["parent_id"]
        else None
    )
    return ReadableSpan(
        name=span["name"],
        context=SpanContext(trace_id, int(span["span_id"], 16), False, FLAGS),
        parent=parent,
        attributes=span["attributes"],
        start_time=span["end_ns"] - 1,
        end_time=span["end_ns"],
    )


def _single_turn(case: Case) -> bool:
    """True if a live processor sees this case as one turn: one local root that ends last."""
    raws = _raw(case)
    roots = [r for r in raws if not r.parent_id or r.remote_parent]
    return (
        len(roots) == 1
        and not case.get("truncated", False)
        and roots[0].end_ns == max(r.end_ns for r in raws)
    )


PROCESSOR_CASES = [c for c in TURNS if _single_turn(c)]


def _list(attrs: Mapping[str, object], key: str) -> list[object]:
    value = attrs[key]
    assert isinstance(value, Sequence) and not isinstance(value, str)
    return list(value)


@pytest.mark.parametrize("case", PROCESSOR_CASES, ids=_ids(PROCESSOR_CASES))
def test_processor_emits_the_vector(case: Case) -> None:
    """The live processor emits the `ctxflow.usage` span the vector expects (or none)."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tools = frozenset(case.get("retrieval_tools", []))
    processor = UsageProcessor(case.get("threshold", 0.2), provider, tools, KEY)
    for span in sorted(case["spans"], key=lambda s: s["end_ns"]):
        processor.on_end(_readable(span))
    assert processor.force_flush()
    emitted = [s for s in exporter.get_finished_spans() if s.name == USAGE_SPAN_NAME]
    expected = case["expected"]
    if expected is None or not (expected["expected_retrievals"] or expected["chunk_ids"]):
        assert emitted == []  # no answer, or nothing retrieved: the SDK emits no usage span
        return
    assert len(emitted) == 1
    attrs = emitted[0].attributes or {}
    pseudonyms = [id_hash(i, KEY) for i in expected["chunk_ids"]]
    assert _list(attrs, USAGE_CHUNK_IDS) == pseudonyms
    assert _list(attrs, USAGE_SCORES) == expected["scores"]
    assert _list(attrs, USAGE_USED_CHUNK_IDS) == [
        id_hash(i, KEY) for i in expected["used_chunk_ids"]
    ]
    assert attrs[USAGE_THRESHOLD] == expected["threshold"]
    assert attrs[USAGE_COMPLETE] is expected["complete"]
    assert attrs[USAGE_EXPECTED_RETRIEVALS] == expected["expected_retrievals"]
    assert attrs[USAGE_FOUND_RETRIEVALS] == expected["found_retrievals"]
    assert attrs[USAGE_METHOD] == METHOD
    parent = emitted[0].parent
    assert parent is not None
    assert f"{parent.span_id:016x}" == expected["parent_span_id"]


@pytest.mark.parametrize("case", TEXTS, ids=_ids(TEXTS))
def test_text_hash_vectors(case: Case) -> None:
    """Normalization and hash of a chunk text match the vector, in every custody mode."""
    assert normalize_text(case["text"]) == case["normalized"]
    assert text_hash(case["text"], TEXT_KEY) == case["hash"]
    assert text_hash(case["text"], None) is None
    for custody in (True, False):
        assert Hashing(TEXT_KEY, custody).text(case["text"]) == (case["hash"] or "")
    assert Hashing(None, custody=True).text(case["text"]) == ""
    assert Hashing(None, custody=False).text(case["text"]) == (case["unkeyed_hash"] or "")


def test_source_hash_vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    """`source_hash` matches the vector; without a key: none with custody, sha256 without."""
    data = json.loads(conformance_vectors("source-hash.json").read_text(encoding="utf-8"))
    monkeypatch.setenv("CTXFLOW_HMAC_KEY", data["key"])
    key = data["key"].encode()
    for case in data["cases"]:
        document = bytes.fromhex(case["data_hex"])
        assert source_hash(document) == case["hash"]
        for custody in (True, False):
            assert Hashing(key, custody).data(document) == case["hash"]
        assert Hashing(None, custody=True).data(document) is None
        assert Hashing(None, custody=False).data(document) == case["unkeyed_hash"]
    monkeypatch.delenv("CTXFLOW_HMAC_KEY")
    monkeypatch.setenv("CTXFLOW_CUSTODY", "on")
    assert all(source_hash(bytes.fromhex(c["data_hex"])) is None for c in data["cases"])


def test_chunk_id_vectors() -> None:
    """The deterministic chunk id of the coordinates matches the vector."""
    data = json.loads(conformance_vectors("chunk-id.json").read_text(encoding="utf-8"))
    for case in data["cases"]:
        coordinates = (
            case["source_id"],
            case["source_version"],
            case["chunker_version"],
            case["ordinal"],
        )
        assert chunk_id(*coordinates) == case["id"]


def test_id_pseudonym_vectors() -> None:
    """With custody the pseudonym matches the vector (none without a key); without, the id."""
    data = json.loads(conformance_vectors("chunk-id.json").read_text(encoding="utf-8"))
    pseudonyms = data["pseudonym"]
    key = pseudonyms["key"].encode()
    for case in pseudonyms["cases"]:
        assert id_hash(case["id"], key) == case["hash"]
        assert id_hash(case["id"], None) is None
        assert Hashing(key, custody=True).item_id(case["id"]) == case["hash"]
        assert Hashing(key, custody=False).item_id(case["id"]) == case["id"]
        assert Hashing(None, custody=False).item_id(case["id"]) == case["id"]
    assert key_id(key) == pseudonyms["key_id"]
    assert pseudonyms["recognition"]
    for case in pseudonyms["recognition"]:
        assert id_hash(case["id"], key) == case["pseudonym"]
        assert Hashing(key, custody=True).item_id(case["id"]) == case["pseudonym"]
