"""Collector custody: adversarial OTLP/JSON through the real collector binary; HMAC parity."""

import hashlib
import hmac
import re
import time
from collections.abc import Mapping
from pathlib import Path

import pytest
from _support import HMAC_KEY, MARKER, Collector, attr, attrs_of, kvlist_attr
from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_otel.text import id_hash
from ctxflow_semconv import (
    CUSTODY_HASHES,
    CUSTODY_HMAC_PREFIX,
    CUSTODY_LEN_PREFIX,
    CUSTODY_STATUS_DESCRIPTION_LEN,
    USAGE_SPAN_NAME,
    content_kind,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Status
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

HEX64 = re.compile(r"[0-9a-f]{64}")
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"


def json_span(
    name: str,
    span_id: str,
    attributes: list[dict[str, object]],
    events: list[dict[str, object]] | None = None,
    status: dict[str, object] | None = None,
) -> dict[str, object]:
    """An OTLP/JSON span."""
    return {
        "traceId": TRACE_ID,
        "spanId": span_id,
        "name": name,
        "kind": 1,
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": attributes,
        "events": events or [],
        "status": status or {},
    }


def expected_hmac(value: str) -> str:
    """HMAC-SHA256 hex of `s:` + the UTF-8 value with the collector key."""
    return hmac.new(HMAC_KEY.encode(), b"s:" + value.encode(), hashlib.sha256).hexdigest()


def assert_redacted(attrs: Mapping[str, object], key: str, value: str) -> None:
    """`key` is gone and its length (UTF-8 bytes) and HMAC are exact."""
    assert key not in attrs
    assert attrs[CUSTODY_LEN_PREFIX + key] == len(value.encode())
    tag = attrs[CUSTODY_HMAC_PREFIX + key]
    assert isinstance(tag, str)
    assert HEX64.fullmatch(tag)
    assert tag == expected_hmac(value)


def test_collector_strips_adversarial_content(collector: Collector) -> None:
    top = f"top-level {MARKER}"
    indexed = f"indexed message {MARKER}"
    far = f"index forty {MARKER}"
    event_value = f"event content {MARKER}"
    exc_message = f"boom {MARKER}"
    exc_stack = f"Traceback ... ValueError: boom {MARKER}"
    status_text = f"status {MARKER}"
    metadata = (
        '{"ctxflow.turn": 3, "ctxflow.data.row_count": {"deep": "' + MARKER + '"},'
        ' "text": "' + MARKER + '"}'
    )
    span = json_span(
        "adversarial",
        "00f067aa0ba902b7",
        [
            attr("input.value", top),
            {  # a kvlist parent hides `input.value` from the flat patterns
                "key": "input",
                "value": {
                    "kvlistValue": {"values": [attr("value", f"nested {MARKER}")]},
                },
            },
            attr("llm.input_messages.5.message.content", indexed),
            attr("llm.input_messages.40.message.content", far),  # index >= 32
            attr("metadata", metadata),
            attr("ctxflow.turn", "3"),
            # Filter keys that cannot be filtered: index >= 32 and a sub-key of a filter key.
            attr("retrieval.documents.40.document.metadata", f'{{"text": "{MARKER}"}}'),
            attr("metadata.extra", f"extra {MARKER}"),
            # A kvlist parent of an indexed pattern (`llm.input_messages.*.message.content`).
            kvlist_attr("llm.input_messages.5", [attr("message.content", f"kv {MARKER}")]),
            # Injected custody keys: scratch, and a string where an int length belongs.
            attr("ctxflow.custody.tmp.s.metadata", f"scratch {MARKER}"),
            attr("ctxflow.custody.tmp.a.input.value", f"scratch {MARKER}"),
            attr("ctxflow.custody.len.output.value", f"fake length {MARKER}"),
        ],
        events=[
            {
                "name": "exception",
                "timeUnixNano": "1700000000500000000",
                "attributes": [
                    attr("exception.type", "ValueError"),
                    attr("exception.message", exc_message),
                    attr("exception.stacktrace", exc_stack),
                ],
            },
            {
                "name": "llm.chunk",
                "timeUnixNano": "1700000000600000000",
                "attributes": [attr("gen_ai.completion", event_value)],
            },
        ],
        status={"code": 2, "message": status_text},
    )
    # `metadata` is not JSON, so no filtered copy exists: a client scratch copy must not be used.
    scratch = json_span(
        "scratch",
        "00f067aa0ba902b8",
        [
            attr("metadata", f"not json {MARKER}"),
            kvlist_attr("ctxflow.custody.tmp.a.metadata", [attr("ctxflow.turn", "9")]),
        ],
    )
    received = collector.send([span, scratch])

    assert MARKER.encode() not in received.raw
    by_span = {s.name: s for s in received.spans}
    scratch_attrs = attrs_of(by_span["scratch"].attributes)
    assert "metadata" not in scratch_attrs
    assert not any(k.startswith("ctxflow.custody.tmp.") for k in scratch_attrs)
    out = by_span["adversarial"]
    attrs = attrs_of(out.attributes)
    events = {e.name: attrs_of(e.attributes) for e in out.events}

    for key in [*attrs, *(k for ev in events.values() for k in ev)]:
        assert content_kind(key) != "drop", key
        assert not key.startswith("ctxflow.custody.tmp."), key
    assert "input" not in attrs

    assert_redacted(attrs, "input.value", top)
    assert_redacted(attrs, "llm.input_messages.5.message.content", indexed)
    assert "llm.input_messages.40.message.content" not in attrs
    assert "retrieval.documents.40.document.metadata" not in attrs
    assert "metadata.extra" not in attrs
    assert "llm.input_messages.5" not in attrs
    assert attrs["ctxflow.turn"] == "3"
    # The injected string length is not kept: no length at all for a key that is absent.
    assert CUSTODY_LEN_PREFIX + "output.value" not in attrs
    # The filter keeps the allowed key with a scalar value and drops the text and nested content.
    assert attrs["metadata"] == '{"ctxflow.turn":3}'

    assert set(events) == {"exception", "llm.chunk"}
    assert events["exception"]["exception.type"] == "ValueError"
    assert_redacted(events["exception"], "exception.message", exc_message)
    assert_redacted(events["exception"], "exception.stacktrace", exc_stack)
    assert_redacted(events["llm.chunk"], "gen_ai.completion", event_value)

    assert out.status.code == Status.STATUS_CODE_ERROR
    assert out.status.message == ""
    assert attrs[CUSTODY_STATUS_DESCRIPTION_LEN] == len(status_text.encode())


PARITY_VALUES = {
    "plain": "just a plain value",
    "crlf_unicode": "line one\r\nlínea dos 中文 \U0001f512\r\nlast",
    "empty": "",
    "len64": "x" * 64,
}
PARITY_KEYS = ("input.value", "output.value", "mcp.request.argument")


@pytest.mark.parametrize("name", PARITY_VALUES)
def test_hmac_and_length_match_the_sdk(collector: Collector, name: str) -> None:
    value = PARITY_VALUES[name]
    span = json_span(
        f"parity-{name}",
        "b7ad6b7169203331",
        [attr(key, value) for key in PARITY_KEYS],
    )
    received = collector.send([span])
    (out,) = received.spans
    from_collector = attrs_of(out.attributes)

    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(CustodySpanExporter(inner, HMAC_KEY.encode())))
    with provider.get_tracer("parity").start_as_current_span(
        "parity", attributes=dict.fromkeys(PARITY_KEYS, value)
    ):
        pass
    (sdk_span,) = inner.get_finished_spans()
    from_sdk = dict(sdk_span.attributes or {})
    assert set(from_sdk) == {
        prefix + key for key in PARITY_KEYS for prefix in (CUSTODY_HMAC_PREFIX, CUSTODY_LEN_PREFIX)
    } | {CUSTODY_HASHES}
    from_sdk.pop(CUSTODY_HASHES)  # the SDK marker: the collector has no hashes to mark here
    for key, sdk_value in from_sdk.items():
        assert from_collector[key] == sdk_value, key
        if key.startswith(CUSTODY_HMAC_PREFIX):
            assert isinstance(sdk_value, str)
            assert HEX64.fullmatch(sdk_value)
    assert len(from_collector) == len(from_sdk)


def test_content_copy_reaches_the_worker_and_not_the_core(
    worker_route: tuple[Collector, Path],
) -> None:
    """The worker route (ADR-006): text only to the worker, custody on the core path, no loop."""
    collector, worker_raw = worker_route
    answer = f"answer text {MARKER}"
    document = f"retrieved document {MARKER}"
    rag = json_span(
        "retrieve",
        "00f067aa0ba902c1",
        [
            attr("output.value", answer),
            attr("retrieval.documents.0.document.id", "doc-1"),
            attr("retrieval.documents.0.document.content", document),
        ],
    )
    usage_attrs = [attr("ctxflow.usage.chunk_ids", "doc-1"), attr("ctxflow.usage.scores", "0.9")]
    usage = json_span(USAGE_SPAN_NAME, "00f067aa0ba902c2", usage_attrs)
    received = collector.send([rag, usage])

    # Core path: custody applied, no text; the usage span arrives with its (unmarked) id keyed.
    assert MARKER.encode() not in received.raw
    by_name = {s.name: s for s in received.spans}
    assert set(by_name) == {"retrieve", USAGE_SPAN_NAME}
    core_rag = attrs_of(by_name["retrieve"].attributes)
    assert_redacted(core_rag, "output.value", answer)
    assert_redacted(core_rag, "retrieval.documents.0.document.content", document)
    core_usage = attrs_of(by_name[USAGE_SPAN_NAME].attributes)
    assert core_usage == {
        "ctxflow.usage.chunk_ids": id_hash("doc-1", HMAC_KEY.encode()),
        "ctxflow.usage.scores": "0.9",
    }

    # Worker side: the copy with the text arrives; the usage span does not (loop guard). Wait until
    # both dumps are stable for longer than the worker batch timeout (2 s), so a late copy of the
    # content on the core path would also be seen.
    def snapshot() -> tuple[bytes, bytes]:
        return collector.all_raw(), worker_raw.read_bytes() if worker_raw.exists() else b""

    end = time.monotonic() + 30
    last, stable_since = snapshot(), time.monotonic()
    while time.monotonic() < end:
        time.sleep(0.2)
        now = snapshot()
        if now != last:
            last, stable_since = now, time.monotonic()
        elif last[1] and time.monotonic() - stable_since > 3:
            break
    core_bytes, worker_bytes = last
    assert answer.encode() in worker_bytes
    assert document.encode() in worker_bytes
    assert USAGE_SPAN_NAME.encode() not in worker_bytes
    assert b"ctxflow.usage.chunk_ids" not in worker_bytes
    assert MARKER.encode() not in core_bytes
