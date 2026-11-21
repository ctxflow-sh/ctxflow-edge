"""Collector custody: adversarial OTLP/JSON through the real collector binary; HMAC parity."""

import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping

import pytest
from conftest import HMAC_KEY, MARKER, Collector, scalar
from ctxflow_otel.custody import redact_attributes
from ctxflow_semconv import (
    CUSTODY_HMAC_PREFIX,
    CUSTODY_LEN_PREFIX,
    CUSTODY_STATUS_DESCRIPTION_LEN,
    content_kind,
)
from opentelemetry.proto.common.v1.common_pb2 import KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status

HEX64 = re.compile(r"[0-9a-f]{64}")
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"


def attr(key: str, value: str) -> dict[str, object]:
    """An OTLP/JSON string attribute."""
    return {"key": key, "value": {"stringValue": value}}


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


def attrs_of(attributes: Iterable[KeyValue]) -> dict[str, str | int | float | bool | bytes | None]:
    """Decoded attribute map of a span or event (repeated KeyValue)."""
    return {kv.key: scalar(kv.value) for kv in attributes}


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
    received = collector.send([span])

    assert MARKER.encode() not in received.raw
    (out,) = received.spans
    attrs = attrs_of(out.attributes)
    events = {e.name: attrs_of(e.attributes) for e in out.events}

    for key in [*attrs, *(k for ev in events.values() for k in ev)]:
        assert content_kind(key) != "drop", key
        assert not key.startswith("ctxflow.custody.tmp."), key
    assert "input" not in attrs

    assert_redacted(attrs, "input.value", top)
    assert_redacted(attrs, "llm.input_messages.5.message.content", indexed)
    assert "llm.input_messages.40.message.content" not in attrs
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

    from_sdk = redact_attributes(dict.fromkeys(PARITY_KEYS, value), HMAC_KEY.encode())
    assert set(from_sdk) == {
        prefix + key for key in PARITY_KEYS for prefix in (CUSTODY_HMAC_PREFIX, CUSTODY_LEN_PREFIX)
    }
    for key, sdk_value in from_sdk.items():
        assert from_collector[key] == sdk_value, key
        if key.startswith(CUSTODY_HMAC_PREFIX):
            assert isinstance(sdk_value, str)
            assert HEX64.fullmatch(sdk_value)
    assert len(from_collector) == len(from_sdk)
