"""Usage worker: the real `ctxflow-edge-worker usage` process, OTLP in, `ctxflow.usage` spans out.

Spans are POSTed as OTLP protobuf to the worker's receiver; the worker exports through its real
ctxflow-otel pipeline to a stub OTLP/HTTP receiver, whose raw bodies are decoded here.
"""

import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from _support import HMAC_KEY, ROOT, STUB, attrs_of, free_port, stop, wait_port
from ctxflow_otel.text import id_hash
from ctxflow_semconv import (
    AGENT_TURN_SPAN,
    USAGE_CHUNK_IDS,
    USAGE_COMPLETE,
    USAGE_EXPECTED_RETRIEVALS,
    USAGE_FOUND_RETRIEVALS,
    USAGE_METHOD,
    USAGE_SCORES,
    USAGE_SPAN_NAME,
    USAGE_USED_CHUNK_IDS,
)
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

# Hand-checked: the answer has 9 words = 7 word 3-grams. ITEM_NEAR shares 6 of them (all but
# "the lazy dog"), ITEM_FAR shares none. lexical-overlap-v1: 6/7 = 0.8571 (4 decimals), 0.0.
ANSWER = "The quick brown fox jumps over the lazy dog"
ITEM_NEAR = "A tale: the quick brown fox jumps over the lazy cat in the yard."
ITEM_FAR = "Quarterly revenue grew by twelve percent in the northern region."
SCORE_NEAR = 0.8571


def _pseudonym(item_id: str) -> str | None:
    """What the worker exports for a chunk id: its HMAC under the customer key."""
    return id_hash(item_id, HMAC_KEY.encode())


@dataclass
class Worker:
    """A running usage worker and the stub that receives what it exports."""

    port: int
    exported: Path
    proc: subprocess.Popen[bytes]

    def post(self, spans: list[Span]) -> None:
        """POST one OTLP/protobuf request with `spans` to the worker."""
        request = ExportTraceServiceRequest()
        scope = request.resource_spans.add().scope_spans.add()
        scope.spans.extend(spans)
        http = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/traces",
            data=request.SerializeToString(),
            headers={"Content-Type": "application/x-protobuf"},
        )
        with urllib.request.urlopen(http, timeout=10) as response:
            assert response.status == 200

    def usage_spans(self) -> list[Span]:
        """Every `ctxflow.usage` span exported so far."""
        raw = self.exported.read_bytes() if self.exported.exists() else b""
        try:  # concatenated protobuf messages merge into one request
            decoded = ExportTraceServiceRequest.FromString(raw)
        except DecodeError:  # the stub is still writing a body
            return []
        spans = [s for rs in decoded.resource_spans for ss in rs.scope_spans for s in ss.spans]
        return [s for s in spans if s.name == USAGE_SPAN_NAME]

    def wait_usage(self, count: int, timeout: float = 20.0) -> list[Span]:
        """Block until at least `count` usage spans were exported."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            spans = self.usage_spans()
            if len(spans) >= count:
                return spans
            time.sleep(0.1)
        raise TimeoutError(f"expected {count} ctxflow.usage spans, got {len(self.usage_spans())}")

    def shutdown(self) -> list[Span]:
        """SIGTERM the worker (it flushes what is buffered, then its exporter) and return spans."""
        self.proc.terminate()
        assert self.proc.wait(timeout=20) == 0
        return self.usage_spans()


@contextmanager
def running_worker(tmp: Path, **limits: str) -> Iterator[Worker]:
    """The worker process on a free port, exporting to a stub; `limits` are `*_USAGE_*` settings."""
    stub_port, port = free_port(), free_port()
    exported = tmp / "exported.bin"
    started: list[subprocess.Popen[bytes]] = []
    env = {
        **os.environ,
        "CTXFLOW_WORKER_USAGE_PORT": str(port),
        "CTXFLOW_WORKER_LOG_LEVEL": "warning",
        "CTXFLOW_HMAC_KEY": HMAC_KEY,
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{stub_port}",
        "OTEL_BSP_SCHEDULE_DELAY": "200",
        **{f"CTXFLOW_WORKER_USAGE_{k.upper()}": v for k, v in limits.items()},
    }
    log = tmp / "worker.log"
    try:
        started.append(
            subprocess.Popen(
                [sys.executable, str(STUB), str(stub_port), "--raw", str(exported)],
                stdout=subprocess.DEVNULL,
            )
        )
        wait_port(stub_port, started[-1])
        with log.open("wb") as log_fh:
            proc = subprocess.Popen(
                [sys.executable, "-m", "ctxflow_edge_worker.cli", "usage"],
                cwd=ROOT,
                env=env,
                stdout=log_fh,
                stderr=log_fh,
            )
        started.append(proc)
        wait_port(port, proc, log)
        yield Worker(port, exported, proc)
    finally:
        stop(started)


@pytest.fixture
def worker(tmp_path: Path) -> Iterator[Worker]:
    """Worker with a short settle; the eviction cap is far away."""
    with running_worker(tmp_path, settle_s="0.5", idle_timeout_s="5") as w:
        yield w


def _kv(key: str, value: str) -> KeyValue:
    return KeyValue(key=key, value=AnyValue(string_value=value))


def _id(trace: int, span: int | None = None) -> bytes:
    """16-byte trace id, or 8-byte span id when `span` is given."""
    return (trace if span is None else span).to_bytes(16 if span is None else 8, "big")


def root_span(trace: int, span: int, answer: str | None = ANSWER) -> Span:
    """An explicit root: empty parent, `agent.turn`, the answer in `output.value`."""
    attributes = [] if answer is None else [_kv("output.value", answer)]
    return Span(
        trace_id=_id(trace),
        span_id=_id(trace, span),
        name=AGENT_TURN_SPAN,
        end_time_unix_nano=3,
        attributes=attributes,
    )


def retrieval_span(trace: int, span: int, parent: int, docs: dict[str, str | None]) -> Span:
    """A RETRIEVER child of `parent`; a doc whose text is None carries an id only."""
    attributes = [_kv("openinference.span.kind", "RETRIEVER")]
    for i, (doc_id, text) in enumerate(docs.items()):
        prefix = f"retrieval.documents.{i}.document."
        attributes.append(_kv(prefix + "id", doc_id))
        if text is not None:
            attributes.append(_kv(prefix + "content", text))
    return Span(
        trace_id=_id(trace),
        span_id=_id(trace, span),
        parent_span_id=_id(trace, parent),
        name="retrieve",
        end_time_unix_nano=2,
        attributes=attributes,
    )


def _array(span: Span, key: str) -> list[str | float]:
    """Decoded array attribute of `span`."""
    value = next(kv.value for kv in span.attributes if kv.key == key)
    return [v.string_value or v.double_value for v in value.array_value.values]


def assert_child_and_link_of_root(usage: Span, trace: int, root: int) -> None:
    """The usage span sits in the turn's trace, as a child of the root and linked to it."""
    assert usage.trace_id == _id(trace)
    assert usage.parent_span_id == _id(trace, root)
    assert [(link.trace_id, link.span_id) for link in usage.links] == [
        (_id(trace), _id(trace, root))
    ]


def test_complete_turn_emits_one_usage_span_with_lexical_scores(worker: Worker) -> None:
    trace, root = 0xA1, 0x01
    worker.post(
        [
            root_span(trace, root),
            retrieval_span(trace, 0x02, root, {"near": ITEM_NEAR, "far": ITEM_FAR}),
        ]
    )
    spans = worker.wait_usage(1)
    spans = [s for s in spans if s.trace_id == _id(trace)]
    assert len(spans) == 1
    usage = spans[0]
    attrs = attrs_of(usage.attributes)
    assert attrs[USAGE_COMPLETE] is True
    assert attrs[USAGE_METHOD] == "lexical-overlap-v1"
    assert attrs[USAGE_EXPECTED_RETRIEVALS] == 1
    assert attrs[USAGE_FOUND_RETRIEVALS] == 1
    assert _array(usage, USAGE_CHUNK_IDS) == [_pseudonym("near"), _pseudonym("far")]
    assert _array(usage, USAGE_SCORES) == [SCORE_NEAR, 0.0]
    assert _array(usage, USAGE_USED_CHUNK_IDS) == [_pseudonym("near")]
    assert usage.status.code != Status.STATUS_CODE_ERROR
    assert_child_and_link_of_root(usage, trace, root)
    # The worker emits one span per turn: nothing else arrives once it has flushed.
    assert [s.span_id for s in worker.shutdown() if s.trace_id == _id(trace)] == [usage.span_id]


def test_incomplete_turn_is_flagged_and_errors(worker: Worker) -> None:
    trace, root = 0xB1, 0x01
    worker.post(
        [
            root_span(trace, root),
            retrieval_span(trace, 0x02, root, {"near": ITEM_NEAR}),
            retrieval_span(trace, 0x03, root, {"lost": None}),  # ids arrived, text did not
        ]
    )
    usage = worker.wait_usage(1)[0]
    attrs = attrs_of(usage.attributes)
    assert usage.trace_id == _id(trace)
    assert attrs[USAGE_COMPLETE] is False
    assert attrs[USAGE_EXPECTED_RETRIEVALS] == 2
    assert attrs[USAGE_FOUND_RETRIEVALS] == 1
    assert usage.status.code == Status.STATUS_CODE_ERROR
    assert_child_and_link_of_root(usage, trace, root)


def test_late_spans_of_an_evicted_trace_never_complete(tmp_path: Path) -> None:
    evicted, kept_a, kept_b = 0xC1, 0xC2, 0xC3
    with running_worker(
        tmp_path, settle_s="1", idle_timeout_s="10", buffer_max_traces="2"
    ) as worker:
        # The evicted trace is the least recently updated one when the third trace arrives.
        worker.post([retrieval_span(evicted, 0x02, 0x01, {"near": ITEM_NEAR})])
        for trace in (kept_a, kept_b):
            worker.post(
                [
                    root_span(trace, 0x01),
                    retrieval_span(trace, 0x02, 0x01, {"near": ITEM_NEAR}),
                ]
            )
        # Its root and answer show up late: without eviction this turn would be complete.
        worker.post([root_span(evicted, 0x01)])
        exported = worker.wait_usage(2)
        exported = worker.shutdown()
    by_trace = {s.trace_id: attrs_of(s.attributes) for s in exported}
    assert by_trace[_id(kept_a)][USAGE_COMPLETE] is True
    assert by_trace[_id(kept_b)][USAGE_COMPLETE] is True
    assert not [
        s for s in exported if s.trace_id == _id(evicted) and attrs_of(s.attributes)[USAGE_COMPLETE]
    ]
