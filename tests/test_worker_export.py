"""Spans made in worker processes reach the OTLP/HTTP receiver, under their run.

`worker_export_app.py` runs a real LlamaIndex `IngestionPipeline(num_workers=2)` or an
`unstructured-ingest` `Pipeline(num_processes=2)` in a fresh interpreter, started with
`ctxflow_otel.init()` and exporting to the conformance harness receiver, once per start method of
`multiprocessing`. The parent process ends normally (no hang) and the spans of the workers arrive
once each, from another process than the run, with the run span among their ancestors.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from harness import OtlpStub
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span

TIMEOUT_S = 240
APP = Path(__file__).parent / "worker_export_app.py"
SOURCE_ID = "ctxflow.source_id"
SOURCES = {
    "llamaindex": [f"worker-doc-{i}" for i in range(4)],
    "llamaindex-async": [f"worker-doc-{i}" for i in range(4)],
    "unstructured": [f"doc-{i}.md" for i in range(4)],
}
# Spans a worker makes, per library.
WORKER_SPANS = {
    "llamaindex": ["ingest.chunk"],
    "llamaindex-async": ["ingest.chunk"],
    "unstructured": ["ingest.parse", "ingest.chunk", "ingest.upsert"],
}
CASES = [
    # `IngestionPipeline.run` always uses a spawned pool, whatever the default start method is.
    ("llamaindex", "spawn"),
    ("llamaindex-async", "fork"),
    ("llamaindex-async", "spawn"),
    ("llamaindex-async", "forkserver"),
    ("unstructured", "fork"),
    ("unstructured", "spawn"),
    ("unstructured", "forkserver"),
]


class Exported:
    """The spans of the requests a receiver got, with their process and parent."""

    def __init__(self, requests: list[ExportTraceServiceRequest]) -> None:
        """Index the spans by span id."""
        self.spans: dict[bytes, tuple[str, Span]] = {}
        self.exported = 0
        for request in requests:
            for resource_spans in request.resource_spans:
                process = next(
                    a.value.string_value
                    for a in resource_spans.resource.attributes
                    if a.key == "service.instance.id"
                )
                for scope_spans in resource_spans.scope_spans:
                    for span in scope_spans.spans:
                        self.exported += 1
                        self.spans[span.span_id] = (process, span)

    def named(self, name: str) -> list[tuple[str, Span]]:
        """The (process, span) pairs with this span name."""
        return [(p, s) for p, s in self.spans.values() if s.name == name]

    def ancestors(self, span_id: bytes) -> list[bytes]:
        """The span ids above `span_id`, nearest first."""
        found: list[bytes] = []
        parent = self.spans[span_id][1].parent_span_id
        while parent and parent in self.spans:
            found.append(parent)
            parent = self.spans[parent][1].parent_span_id
        return found


def source_of(span: Span) -> str:
    """The `ctxflow.source_id` of a protobuf span."""
    return next(a.value.string_value for a in span.attributes if a.key == SOURCE_ID)


@pytest.mark.parametrize(("library", "method"), CASES, ids=[f"{lib}-{m}" for lib, m in CASES])
def test_worker_spans_are_exported(library: str, method: str) -> None:
    """Every source's span from the worker processes arrives once, below the run span."""
    with OtlpStub() as stub:
        env = {
            **os.environ,
            "OTEL_EXPORTER_OTLP_ENDPOINT": stub.endpoint,
            "OTEL_SERVICE_NAME": "worker-export-test",
            "CTXFLOW_SOURCE_VERSION": "v1",
        }
        done = subprocess.run(
            [sys.executable, str(APP), library, method],
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        root = json.loads(done.stdout.strip().splitlines()[-1])
        exported = Exported(stub.requests)

    (run_process, run), *extra_runs = exported.named("ingest.run")
    assert not extra_runs
    assert run.trace_id.hex() == root["trace_id"]
    run_id = run.span_id
    for name in WORKER_SPANS[library]:
        found = exported.named(name)
        assert sorted(source_of(s) for _, s in found) == sorted(SOURCES[library]), name
        for process, span in found:
            assert process != run_process, f"{name} was not made in a worker process"
            assert span.trace_id.hex() == root["trace_id"]
            assert run_id in exported.ancestors(span.span_id), name
    assert len(exported.spans) == exported.exported, "a span was exported twice"
