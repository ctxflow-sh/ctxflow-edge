"""SDK custody: real spans from a real TracerProvider through `CustodySpanExporter`."""

import hashlib
import hmac
import re
from collections.abc import Mapping

from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_semconv import (
    CUSTODY_HMAC_PREFIX,
    CUSTODY_LEN_PREFIX,
    CUSTODY_STATUS_DESCRIPTION_LEN,
    content_kind,
)
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, SpanContext, Status, StatusCode, TraceFlags

MARKER = "SECRET-MARKER-7c1d9e"
KEY = b"sdk-custody-hmac-key-0123456789abcdef"
HEX64 = re.compile(r"[0-9a-f]{64}")
INPUT = f"top-level input {MARKER} é中"
OUTPUT = f"late output {MARKER}"
EVENT_VALUE = f"event content {MARKER}"
ERROR_TEXT = f"boom {MARKER}"
STATUS_TEXT = f"status {MARKER}"
METADATA = (
    '{"ctxflow.turn": 3, "ctxflow.data.row_count": {"deep": "' + MARKER + '"},'
    ' "text": "' + MARKER + '"}'
)
NOT_JSON = f"not a json object {MARKER}"
LINK_VALUE = f"link content {MARKER}"


def expected_hmac(value: str) -> str:
    """HMAC-SHA256 hex of `s:` + the UTF-8 value, as the SDK custody defines it."""
    return hmac.new(KEY, b"s:" + value.encode(), hashlib.sha256).hexdigest()


def assert_redacted(attrs: Mapping[str, object], key: str, value: str) -> None:
    """`key` is gone and its length (UTF-8 bytes) and HMAC are exact."""
    assert key not in attrs
    assert attrs[CUSTODY_LEN_PREFIX + key] == len(value.encode())
    tag = attrs[CUSTODY_HMAC_PREFIX + key]
    assert isinstance(tag, str)
    assert HEX64.fullmatch(tag)
    assert tag == expected_hmac(value)


def test_no_content_leaves_the_sdk() -> None:
    inner = InMemorySpanExporter()
    raw = InMemorySpanExporter()  # ground truth: the same spans before the custody
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(raw))
    provider.add_span_processor(SimpleSpanProcessor(CustodySpanExporter(inner, KEY)))
    tracer = provider.get_tracer("custody-test")

    linked = SpanContext(
        trace_id=0x0AF7651916CD43DD8448EB211C80319C,
        span_id=0x00F067AA0BA902B7,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    with tracer.start_as_current_span(
        "agent.turn",
        links=[Link(linked, {"input.value": LINK_VALUE, "kept": "ok"})],
        attributes={
            "input.value": INPUT,
            "metadata": METADATA,
            "metadata.raw": NOT_JSON,
            "ctxflow.turn": "3",
        },
    ) as span:
        span.set_attribute("output.value", OUTPUT)  # content set late, before end()
        span.add_event("llm.chunk", {"gen_ai.completion": EVENT_VALUE, "n": 1})
        try:
            raise ValueError(ERROR_TEXT)
        except ValueError as exc:
            span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, STATUS_TEXT))
    provider.shutdown()

    (out,) = inner.get_finished_spans()
    (original,) = raw.get_finished_spans()
    assert isinstance(original, ReadableSpan)

    # 1. The marker is in the input spans and in no byte that reaches the inner exporter.
    assert MARKER.encode() in encode_spans([original]).SerializeToString()
    assert MARKER.encode() not in encode_spans(inner.get_finished_spans()).SerializeToString()

    # 2. No key left with contentKind == "drop" (span and events).
    attrs = dict(out.attributes or {})
    event_attrs = [dict(e.attributes or {}) for e in out.events]
    for key in [*attrs, *(k for ea in event_attrs for k in ea)]:
        assert content_kind(key) != "drop", key

    # 3. Exact custody keys on the span.
    assert_redacted(attrs, "input.value", INPUT)
    assert_redacted(attrs, "output.value", OUTPUT)
    assert_redacted(attrs, "metadata.raw", NOT_JSON)  # a non-JSON filter value is treated as drop
    assert attrs["ctxflow.turn"] == "3"

    # 4. The filter keeps the allowed key with a scalar value only.
    assert attrs["metadata"] == '{"ctxflow.turn":3}'

    # 5. Events: the content event and the exception event.
    by_name = {e.name: dict(e.attributes or {}) for e in out.events}
    assert set(by_name) == {"llm.chunk", "exception"}
    assert_redacted(by_name["llm.chunk"], "gen_ai.completion", EVENT_VALUE)
    assert by_name["llm.chunk"]["n"] == 1
    exc_attrs = by_name["exception"]
    original_exc = {e.name: dict(e.attributes or {}) for e in original.events}["exception"]
    assert exc_attrs["exception.type"] == "ValueError"
    for key in ("exception.message", "exception.stacktrace"):
        value = original_exc[key]
        assert isinstance(value, str)
        assert MARKER in value
        assert_redacted(exc_attrs, key, value)
    assert exc_attrs[CUSTODY_LEN_PREFIX + "exception.message"] == len(ERROR_TEXT)

    # 5b. Links: attributes are redacted too.
    (link,) = out.links
    link_attrs = dict(link.attributes or {})
    assert_redacted(link_attrs, "input.value", LINK_VALUE)
    assert link_attrs["kept"] == "ok"

    # 6. Status: code kept, description cleared, its length recorded.
    assert out.status.status_code is StatusCode.ERROR
    assert not out.status.description
    assert attrs[CUSTODY_STATUS_DESCRIPTION_LEN] == len(STATUS_TEXT.encode())
