"""SDK conformance, tier 2: scenario format, OTLP stub, Python driver and goldens.

The Python driver is run for real (a subprocess that calls `init()` and exports over HTTP to the
stub), like the other SDK drivers will be.
"""

import gzip
import http.client
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from harness import (
    DISTRO_PLACEHOLDER,
    PROFILES,
    SCENARIOS,
    OtlpStub,
    all_scenarios,
    compare,
    golden_path,
    normalize,
    play,
    run_driver,
    scenario_files,
)
from jsonschema import Draft202012Validator
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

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


@pytest.mark.parametrize("path", all_scenarios(), ids=lambda p: p.stem)
def test_scenario_follows_schema(path: Path) -> None:
    """Every scenario (also a one-driver one) validates, is named like its file, has a golden."""
    scenario = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator(SCHEMA).validate(scenario)
    assert scenario["name"] == path.stem
    assert any(golden_path(path, profile).exists() for profile in PROFILES)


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


@pytest.mark.parametrize("value", ["a", 5, 0, -3, 0.5, True, [], ["a"], [1, 2], [0.5], [True]])
def test_schema_accepts_attribute_values(value: object) -> None:
    """Strings, integers, fractional doubles, booleans and homogeneous arrays (empty too)."""
    step = {"op": "span", "name": "s", "attributes": {"k": value}}
    scenario = {"name": "x", "description": "d", "env": {}, "steps": [step]}
    assert Draft202012Validator(SCHEMA).is_valid(scenario)


@pytest.mark.parametrize("value", [[1, 0.5], ["a", 1], {"a": 1}, None])
def test_schema_rejects_attribute_values(value: object) -> None:
    """Mixed arrays, objects and null are not attribute values (1.0 is the integer 1)."""
    step = {"op": "span", "name": "s", "attributes": {"k": value}}
    scenario = {"name": "x", "description": "d", "env": {}, "steps": [step]}
    assert not Draft202012Validator(SCHEMA).is_valid(scenario)


def test_schema_rejects_an_integral_score() -> None:
    """A retrieval score must have a fraction (JavaScript cannot tell 1.0 from 1)."""
    step = {"op": "retrieval", "documents": [{"id": "a", "text": "t", "score": 1.0}]}
    scenario = {"name": "x", "description": "d", "env": {}, "steps": [step]}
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


def test_identity_golden_uses_a_turn_every_language_holds() -> None:
    """Tier 2 turns stay at or below 2^53 - 1 (int64 is covered by the tier 1 vectors)."""
    golden = json.loads(golden_path(SCENARIOS / "identity.json").read_text(encoding="utf-8"))
    for span in _spans(golden):
        assert _attrs(span)["ctxflow.turn"] == {"intValue": str(2**53 - 1)}


def test_goldens_do_not_name_the_sdk() -> None:
    """`telemetry.distro.name` is the placeholder, so one golden serves every SDK."""
    golden = json.loads(golden_path(SCENARIOS / "resource.json").read_text(encoding="utf-8"))
    names = [a["value"] for a in golden["resourceSpans"][0]["resource"]["attributes"]]
    assert {"stringValue": DISTRO_PLACEHOLDER} in names


def test_wrong_distro_name_fails() -> None:
    """The driver declares its distro name; another value in the resource is an error."""
    played = play(SCENARIOS / "resource.json")
    with pytest.raises(ValueError, match="telemetry.distro.name"):
        normalize(played.requests, "full", "some-other-sdk")


def test_stub_reads_a_chunked_body() -> None:
    """`Transfer-Encoding: chunked` without Content-Length (OTel JS) is decoded."""
    request = ExportTraceServiceRequest(
        resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[Span(name="x")])])]
    )
    body = request.SerializeToString()
    with OtlpStub() as stub:
        conn = http.client.HTTPConnection("127.0.0.1", int(stub.endpoint.rsplit(":", 1)[1]))
        conn.request(
            "POST",
            "/v1/traces",
            body=iter([body[:5], body[5:]]),
            headers={"Content-Type": "application/x-protobuf"},
            encode_chunked=True,
        )
        assert conn.getresponse().status == 200
        assert stub.requests == [request]


def test_proxy_variables_do_not_break_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A proxy in the harness environment is not passed to the driver: spans still arrive."""
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    assert _spans(run_driver(SCENARIOS / "resource.json"))


def test_a_driver_that_exports_nothing_fails(tmp_path: Path) -> None:
    """Exit code 0 with no span is an error, not an empty golden."""
    scenario = tmp_path / "x.json"
    scenario.write_text(json.dumps({"name": "x", "description": "d", "env": {}, "steps": []}))
    with pytest.raises(RuntimeError, match="no span"):
        play(scenario)


def test_ordering_survives_a_one_millisecond_clock() -> None:
    """Parents come before children and siblings keep their order with times cut to 1 ms."""
    played = play(SCENARIOS / "rag-turn.json")
    for request in played.requests:
        for rs in request.resource_spans:
            for ss in rs.scope_spans:
                for span in ss.spans:
                    span.start_time_unix_nano -= span.start_time_unix_nano % 1_000_000
                    span.end_time_unix_nano -= span.end_time_unix_nano % 1_000_000
    assert played.normalized() == json.loads(
        golden_path(SCENARIOS / "rag-turn.json").read_text(encoding="utf-8")
    )


def test_structural_order_puts_a_parent_before_its_child() -> None:
    """With identical start times a child never precedes its parent."""
    parent, child = Span(name="a-child"), Span(name="z-parent")
    parent.trace_id = child.trace_id = b"t" * 16
    parent.span_id, child.span_id = b"1" * 8, b"2" * 8
    parent.parent_span_id = b"2" * 8  # "a-child" hangs from "z-parent"
    request = ExportTraceServiceRequest(
        resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[parent, child])])]
    )
    names = [s["name"] for s in _spans(normalize([request]))]
    assert names == ["z-parent", "a-child"]


def test_common_golden_is_what_a_common_driver_is_compared_to() -> None:
    """The `common` golden of rag-turn has neither the usage span nor an empty scope."""
    golden = json.loads(
        golden_path(SCENARIOS / "rag-turn.json", "common").read_text(encoding="utf-8")
    )
    assert [ss["scope"]["name"] for ss in golden["resourceSpans"][0]["scopeSpans"]] == [
        "ctxflow-conformance"
    ]


def test_compare_passes_for_the_reference_and_prints_a_diff_when_it_fails(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`compare python` is green; a changed golden gives a diff and a non-zero code."""
    scenario = SCENARIOS / "resource.json"
    assert compare("python", [scenario]) == 0
    golden = golden_path(scenario)
    real = golden.read_text(encoding="utf-8")
    read = Path.read_text

    def stale(self: Path, *args: Any, **kwargs: Any) -> str:
        text = read(self, *args, **kwargs)
        return text.replace("conformance-resource", "x") if self == golden else text

    monkeypatch.setattr(Path, "read_text", stale)
    assert real != stale(golden)
    assert compare("python", [scenario]) == 1
    assert "-" in capsys.readouterr().err
