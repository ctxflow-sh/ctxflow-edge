"""`UsageProcessor` behaviour that the shared vectors cannot show: eviction and tool roots."""

from collections.abc import Mapping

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
    return UsageProcessor(0.2, provider), exporter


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
