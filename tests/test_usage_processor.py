"""`UsageProcessor` behaviour that the shared vectors cannot show: eviction and tool roots."""

import os
import signal
import time
from collections.abc import Mapping

import ctxflow_otel.usage.processor as processor_module
import pytest
from ctxflow_otel.usage.processor import UsageProcessor
from ctxflow_semconv import USAGE_SPAN_NAME
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanContext, TraceFlags
from opentelemetry.util.types import AnyValue

REFUND = "Refunds are accepted within 30 days of purchase with the original receipt."
ANSWER = "Refunds are accepted within 30 days of purchase."


def _span(
    trace: int,
    span: int,
    parent: int | None,
    name: str,
    attributes: Mapping[str, AnyValue],
    end: int,
    remote: bool = False,
) -> ReadableSpan:
    return ReadableSpan(
        name=name,
        context=SpanContext(trace, span, False, TraceFlags(1)),
        parent=SpanContext(trace, parent, remote, TraceFlags(1)) if parent else None,
        attributes=attributes,
        start_time=end - 1,
        end_time=end,
    )


def _setup() -> tuple[UsageProcessor, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return UsageProcessor(0.2, provider, hmac_key=b"customer-key"), exporter


def _usage(exporter: InMemorySpanExporter) -> list[ReadableSpan]:
    return [s for s in exporter.get_finished_spans() if s.name == USAGE_SPAN_NAME]


def _turn(processor: UsageProcessor, trace: int) -> None:
    retriever = {
        "openinference.span.kind": "RETRIEVER",
        "retrieval.documents.0.document.id": "refund",
        "retrieval.documents.0.document.content": REFUND,
    }
    processor.on_end(_span(trace, 2, 1, "retrieval", retriever, 10))
    processor.on_end(_span(trace, 1, None, "agent.turn", {"output.value": ANSWER}, 20))


def test_an_evicted_trace_is_never_scored() -> None:
    """A trace pushed out of the buffer does not come back as a complete turn."""
    processor, exporter = _setup()
    retriever = {
        "retrieval.documents.0.document.id": "refund",
        "retrieval.documents.0.document.content": REFUND,
    }
    processor.on_end(_span(1, 2, 1, "retrieval", retriever, 10))  # trace 1: child only
    for trace in range(2, 1100):  # 1000 traces fit: trace 1 is evicted
        processor.on_end(_span(trace, 2, 1, "x", {}, 10))
    processor.on_end(_span(1, 1, None, "agent.turn", {"output.value": ANSWER}, 20))
    assert processor.force_flush()
    assert _usage(exporter) == []
    _turn(processor, 5000)  # a new trace is scored as usual
    assert processor.force_flush()
    assert len(_usage(exporter)) == 1


def test_a_remote_tool_root_is_not_a_turn_but_a_plain_root_with_retrieval_is() -> None:
    """An MCP tool server root is skipped; a local root with an answer and items is scored."""
    processor, exporter = _setup()
    docs = {
        "retrieval.documents.0.document.id": "refund",
        "retrieval.documents.0.document.content": REFUND,
    }
    processor.on_end(_span(1, 2, 1, "retrieval", docs, 10))
    tool_root = {"output.value": ANSWER, "openinference.span.kind": "TOOL"}
    processor.on_end(_span(1, 1, 99, "mcp.tool search", tool_root, 20, remote=True))
    processor.on_end(_span(2, 2, 1, "retrieval", docs, 10))
    processor.on_end(_span(2, 1, 99, "handle_request", {"output.value": ANSWER}, 20, remote=True))
    assert processor.force_flush()
    assert [s.context.trace_id for s in _usage(exporter)] == [2]


def test_a_dropped_span_marks_its_trace_so_it_is_never_scored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full queue drops a span: the turn is not emitted as complete with the items lost."""
    monkeypatch.setattr(processor_module, "_QUEUE", 1)
    processor, exporter = _setup()
    docs = {
        "retrieval.documents.0.document.id": "refund",
        "retrieval.documents.0.document.content": REFUND,
    }
    with processor._lock:  # the worker thread is busy: nothing leaves the queue
        processor.on_end(_span(1, 2, 1, "retrieval", docs, 10))
        time.sleep(0.2)  # the worker took it and now waits for the lock
        processor.on_end(_span(1, 3, 1, "x", {}, 11))  # fills the queue
        processor.on_end(_span(1, 4, 1, "x", {}, 12))  # dropped
    processor.on_end(_span(1, 1, None, "agent.turn", {"output.value": ANSWER}, 20))
    assert processor.force_flush()
    assert _usage(exporter) == []


def test_a_forked_child_does_not_hang_nor_repeat_the_parents_work() -> None:
    """The child of a fork starts clean: no held lock, no queued spans of the parent."""
    processor, exporter = _setup()
    _turn(processor, 1)  # starts the worker thread
    assert processor.force_flush()
    exporter.clear()
    processor._lock.acquire()  # as the worker thread does inside `_add`
    processor._queue.put(_span(2, 1, None, "agent.turn", {"output.value": ANSWER}, 20))
    pid = os.fork()
    if pid == 0:  # child
        status = 1
        try:
            signal.alarm(10)  # a hang is a failure, not a stuck test run
            _turn(processor, 3)
            if processor.force_flush(5000):
                status = 0 if [s.context.trace_id for s in _usage(exporter)] == [3] else 2
        finally:
            os._exit(status)
    processor._lock.release()
    _, code = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(code) == 0
