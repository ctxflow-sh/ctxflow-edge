"""LlamaIndex node postprocessors give a `retrieval.select` step with no code of the application.

`llamaindex_postprocessors_app.py` runs a real query engine in a fresh interpreter, started with
`ctxflow_otel.init()` or `ctxflow-instrument`, and exports to the conformance harness receiver.
Contract: the "LlamaIndex node postprocessors" section of the README of `packages/otel` and section
4.10 of the SDK specification.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from harness import OtlpStub
from opentelemetry.proto.common.v1.common_pb2 import AnyValue

TIMEOUT_S = 120
APP = Path(__file__).parent / "llamaindex_postprocessors_app.py"
NODES = ["node-1", "node-2", "node-3"]
OPT_OUT = {"OTEL_PYTHON_DISABLED_INSTRUMENTATIONS": "ctxflow_llamaindex_select"}
STARTS = ["init", "auto"]


def _value(value: AnyValue) -> Any:
    kind = value.WhichOneof("value")
    assert kind is not None
    if kind == "array_value":
        return [_value(v) for v in value.array_value.values]
    return getattr(value, kind)


def _run(
    case: str, start: str, extra: dict[str, str]
) -> tuple[Any, list[tuple[str, dict[str, Any]]]]:
    """What the app printed and the (name, attributes) of every span it exported."""
    command = [sys.executable, str(APP), case, start]
    if start == "auto":
        command.insert(0, str(Path(sys.executable).parent / "ctxflow-instrument"))
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("CTXFLOW_", "OTEL_"))}
    with OtlpStub() as stub:
        env = {
            **clean,
            "OTEL_EXPORTER_OTLP_ENDPOINT": stub.endpoint,
            "OTEL_SERVICE_NAME": "postprocessors-test",
            "NO_PROXY": "127.0.0.1,localhost",
            **extra,
        }
        done = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
        assert done.returncode == 0, done.stderr[-2000:]
        spans = [
            (span.name, {a.key: _value(a.value) for a in span.attributes})
            for request in stub.requests
            for resource_spans in request.resource_spans
            for scope_spans in resource_spans.scope_spans
            for span in scope_spans.spans
        ]
    assert spans, "nothing was exported"
    return json.loads(done.stdout.strip().splitlines()[-1]), spans


def _select_steps(spans: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    return [attributes for name, attributes in spans if name == "retrieval.select"]


@pytest.mark.parametrize("start", STARTS)
def test_own_postprocessor_gives_one_select_step(start: str) -> None:
    """One step named after the class: what it received, in order, and what it kept."""
    ran, spans = _run("own", start, {})
    assert sorted(ran["received"]) == NODES
    assert ran["kept"] == [ran["received"][0], ran["received"][2]]
    (step,) = _select_steps(spans)
    assert step["ctxflow.selection.name"] == "KeepFirstAndLast"
    assert step["ctxflow.tool.kind"] == "select"
    assert step["ctxflow.selection.input_ids"] == ran["received"]
    assert step["ctxflow.retrieval.item_ids"] == ran["kept"]
    # README and SDK specification 4.10: the sha256 of each text, in order, and never the text.
    texts = {node: f"Text of node {node.removeprefix('node-')}." for node in NODES}
    for key, ids in (
        ("ctxflow.selection.input_hashes", ran["received"]),
        ("ctxflow.retrieval.item_hashes", ran["kept"]),
    ):
        assert step[key] == [hashlib.sha256(texts[i].encode()).hexdigest() for i in ids], key
    for key, value in step.items():
        assert not any(text in str(value) for text in texts.values()), key


def test_reranker_recorded_by_openinference_gives_no_select_step() -> None:
    """The reranker span holds the documents received and returned, so it is the only record."""
    ran, spans = _run("reranker", "auto", {})
    assert ran["kept"] == ["node-3", "node-2"]
    (reranker,) = [a for _, a in spans if a.get("openinference.span.kind") == "RERANKER"]
    for side, count in (("input", 3), ("output", 2)):
        ids = [reranker[f"reranker.{side}_documents.{i}.document.id"] for i in range(count)]
        assert sorted(ids) == (NODES if side == "input" else sorted(ran["kept"]))
        assert f"reranker.{side}_documents.{count}.document.id" not in reranker
    assert _select_steps(spans) == []


@pytest.mark.parametrize("start", STARTS)
def test_opt_out_gives_no_select_step(start: str) -> None:
    """The documented opt-out leaves the postprocessor without a step."""
    ran, spans = _run("own", start, OPT_OUT)
    assert len(ran["received"]) == 3 and len(ran["kept"]) == 2
    assert _select_steps(spans) == []
