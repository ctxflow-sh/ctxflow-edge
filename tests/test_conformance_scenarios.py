"""SDK conformance, tier 2: scenario format, OTLP stub, Python driver and goldens.

The Python driver is run for real (a subprocess that calls `init()` and exports over HTTP to the
stub), like the other SDK drivers will be.
"""

import gzip
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from harness import SCENARIOS, OtlpStub, golden_path, run_driver, scenario_files
from jsonschema import Draft202012Validator
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

Json = dict[str, Any]
SCHEMA = json.loads((SCENARIOS / "schema.json").read_text(encoding="utf-8"))
FILES = scenario_files()
IDS = [p.stem for p in FILES]


def _spans(document: Json) -> list[Json]:
    return [s for rs in document["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]


def _attrs(span: Json) -> dict[str, Any]:
    return {a["key"]: a["value"] for a in span["attributes"]}


def test_schema_is_valid() -> None:
    """`schema.json` is a valid JSON Schema."""
    Draft202012Validator.check_schema(SCHEMA)


def test_there_are_at_least_the_first_scenarios() -> None:
    """The first scenarios exist: rag-turn and the minimal conversation, identity and resource."""
    assert {"rag-turn", "conversation", "identity", "resource"} <= set(IDS)


@pytest.mark.parametrize("path", FILES, ids=IDS)
def test_scenario_follows_schema(path: Path) -> None:
    """Each scenario validates against the schema, is named like its file and has a golden."""
    scenario = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator(SCHEMA).validate(scenario)
    assert scenario["name"] == path.stem
    assert golden_path(path).exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"op": "span"},  # no name
        {"op": "conversation", "id": "c", "steps": [], "turn": -1},
        {"op": "conversation", "id": "c", "steps": [], "turn": 2**63},
        {"op": "llm", "output": "x", "extra": 1},
        {"op": "unknown"},
    ],
    ids=["span-no-name", "turn-negative", "turn-too-big", "extra-field", "unknown-op"],
)
def test_schema_rejects_bad_steps(bad: Json) -> None:
    """The schema refuses malformed steps."""
    scenario = {"name": "x", "description": "d", "env": {}, "steps": [bad]}
    assert not Draft202012Validator(SCHEMA).is_valid(scenario)


def test_schema_refuses_to_set_the_endpoint() -> None:
    """A scenario cannot set the endpoint: the harness owns it."""
    scenario = {
        "name": "x",
        "description": "d",
        "env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://elsewhere"},
        "steps": [],
    }
    assert not Draft202012Validator(SCHEMA).is_valid(scenario)


def _post(url: str, body: bytes, headers: dict[str, str]) -> int:
    request = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return error.code


def test_stub_accepts_protobuf_plain_and_gzip_only_on_the_traces_path() -> None:
    """The stub keeps protobuf bodies (plain or gzip) at `/v1/traces` and refuses the rest."""
    body = ExportTraceServiceRequest().SerializeToString()
    proto = {"Content-Type": "application/x-protobuf"}
    with OtlpStub() as stub:
        url = f"{stub.endpoint}/v1/traces"
        assert _post(url, body, proto) == 200
        assert _post(url, gzip.compress(body), {**proto, "Content-Encoding": "gzip"}) == 200
        assert _post(url, b"{}", {"Content-Type": "application/json"}) == 415
        assert _post(f"{stub.endpoint}/v1/metrics", body, proto) == 404
        assert len(stub.requests) == 2


@pytest.mark.parametrize("path", FILES, ids=IDS)
def test_python_driver_matches_golden_and_is_repeatable(path: Path) -> None:
    """Two runs of the Python driver give the same JSON, and it is the golden."""
    first, second = run_driver(path), run_driver(path)
    assert first == second
    assert first == json.loads(golden_path(path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", FILES, ids=IDS)
def test_golden_is_normalized(path: Path) -> None:
    """No times, no random ids, no SDK version; ids by order; attributes sorted."""
    text = golden_path(path).read_text(encoding="utf-8")
    golden = json.loads(text)
    assert "UnixNano" not in text
    spans = _spans(golden)
    assert [s["spanId"] for s in spans] == [f"{i:016x}" for i in range(1, len(spans) + 1)]
    for rs in golden["resourceSpans"]:
        keys = [a["key"] for a in rs["resource"]["attributes"]]
        assert not [k for k in keys if k.startswith("telemetry.sdk.")]
        assert "telemetry.distro.version" not in keys
        assert "service.instance.id" not in keys
    for span in spans:
        keys = list(_attrs(span))
        assert keys == sorted(keys)


def test_rag_turn_golden_holds_text_ids_and_the_usage_span() -> None:
    """The core replays `rag-turn`: texts and ids stay, and the Python usage span is there."""
    golden = json.loads(golden_path(SCENARIOS / "rag-turn.json").read_text(encoding="utf-8"))
    spans = {s["name"]: s for s in _spans(golden)}
    retrieve, generate, usage = (
        _attrs(spans[n]) for n in ("retrieve", "generate", "ctxflow.usage")
    )
    assert retrieve["retrieval.documents.0.document.id"] == {"stringValue": "doc-warranty"}
    assert "two year" in retrieve["retrieval.documents.0.document.content"]["stringValue"]
    assert "two year" in generate["llm.output_messages.0.message.content"]["stringValue"]
    used = usage["ctxflow.usage.used_chunk_ids"]["arrayValue"]["values"]
    assert used == [{"stringValue": "doc-warranty"}]
    assert usage["ctxflow.usage.method"] == {"stringValue": "lexical-overlap-v1"}


def test_common_profile_drops_what_only_python_makes() -> None:
    """Profile `common` has no usage span and no item identity attributes."""
    document = run_driver(SCENARIOS / "rag-turn.json", profile="common")
    spans = _spans(document)
    assert "ctxflow.usage" not in {s["name"] for s in spans}
    assert not [k for s in spans for k in _attrs(s) if k.startswith("ctxflow.retrieval.item_")]


def test_identity_golden_keeps_the_int64_turn() -> None:
    """A turn above 2^53 is exported as an exact int64 (`intValue` is a decimal string)."""
    golden = json.loads(golden_path(SCENARIOS / "identity.json").read_text(encoding="utf-8"))
    for span in _spans(golden):
        assert _attrs(span)["ctxflow.turn"] == {"intValue": "9223372036854775807"}
