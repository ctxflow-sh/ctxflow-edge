"""Shared helpers: constants, process control and the client of the running collector."""

import json
import socket
import subprocess
import time
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT / "collector" / "build" / "ctxflow-collector"
STUB = ROOT / "examples" / "agent-mcp" / "stub.py"
HMAC_KEY = "tests-custody-hmac-key-0123456789abcdef"
MARKER = "SECRET-MARKER-7c1d9e"


def free_port() -> int:
    """A port that is free right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_port(
    port: int, proc: subprocess.Popen[bytes], log: Path | None = None, timeout: float = 20.0
) -> None:
    """Block until something listens on the port; fail fast if `proc` exits (with the log tail)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            tail = log.read_text("utf-8", "replace")[-2000:] if log else ""
            raise RuntimeError(f"process {proc.pid} exited with {proc.returncode}:\n{tail}")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    tail = log.read_text("utf-8", "replace")[-2000:] if log else ""
    raise TimeoutError(f"nothing listens on {port}:\n{tail}")


def stop(procs: list[subprocess.Popen[bytes]]) -> None:
    """Terminate every process we started (by PID) and wait for it."""
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def scalar(value: AnyValue) -> str | int | float | bool | bytes | None:
    """The scalar of an OTLP value (`None` for an unset, array or kvlist value)."""
    kind = value.WhichOneof("value")
    if kind == "string_value":
        return value.string_value
    if kind == "int_value":
        return value.int_value
    if kind == "double_value":
        return value.double_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "bytes_value":
        return value.bytes_value
    return None


@dataclass
class Received:
    """What the stub core received for one send: raw decompressed bytes and the decoded spans."""

    raw: bytes
    spans: list[Span]


class Collector:
    """A running collector (gateway config + generated custody) that forwards to the stub."""

    def __init__(self, http_port: int, raw_path: Path) -> None:
        self._url = f"http://127.0.0.1:{http_port}/v1/traces"
        self._raw_path = raw_path

    @property
    def endpoint(self) -> str:
        """OTLP/HTTP traces URL of the collector."""
        return self._url

    def all_raw(self) -> bytes:
        """Everything the stub core has received so far (all request bodies, decompressed)."""
        return self._raw_path.read_bytes() if self._raw_path.exists() else b""

    def send(self, spans: list[dict[str, object]], timeout: float = 20.0) -> Received:
        """POST OTLP/JSON spans and wait until the stub has all of them."""
        offset = self._raw_path.stat().st_size if self._raw_path.exists() else 0
        body = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": "custody-test"}}
                        ]
                    },
                    "scopeSpans": [{"scope": {"name": "custody-test"}, "spans": spans}],
                }
            ]
        }
        request = urllib.request.Request(
            self._url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 200
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            raw = self._raw_path.read_bytes()[offset:] if self._raw_path.exists() else b""
            # Concatenated protobuf messages merge, so several batches decode as one request.
            try:
                decoded = ExportTraceServiceRequest.FromString(raw)
            except DecodeError:  # the stub is still writing this body
                time.sleep(0.1)
                continue
            received = [
                s for rs in decoded.resource_spans for ss in rs.scope_spans for s in ss.spans
            ]
            if len(received) >= len(spans):
                return Received(raw, received)
            time.sleep(0.1)
        raise TimeoutError("the stub did not receive the spans")


def attr(key: str, value: str) -> dict[str, object]:
    """An OTLP/JSON string attribute."""
    return {"key": key, "value": {"stringValue": value}}


def kvlist_attr(key: str, values: list[dict[str, object]]) -> dict[str, object]:
    """An OTLP/JSON kvlist attribute (a map value)."""
    return {"key": key, "value": {"kvlistValue": {"values": values}}}


def attrs_of(attributes: Iterable[KeyValue]) -> dict[str, str | int | float | bool | bytes | None]:
    """Decoded attribute map of a span or event (repeated KeyValue)."""
    return {kv.key: scalar(kv.value) for kv in attributes}
