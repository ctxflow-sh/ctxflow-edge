"""Shared fixtures: the real collector binary behind a real OTLP/HTTP stub standing in for core."""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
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


def wait_port(port: int, timeout: float = 20.0) -> None:
    """Block until something listens on the port."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise TimeoutError(f"nothing listens on {port}")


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
            decoded = ExportTraceServiceRequest.FromString(raw)
            received = [
                s for rs in decoded.resource_spans for ss in rs.scope_spans for s in ss.spans
            ]
            if len(received) >= len(spans):
                return Received(raw, received)
            time.sleep(0.1)
        raise TimeoutError("the stub did not receive the spans")


@pytest.fixture(scope="session")
def collector_binary() -> Path:
    """The collector binary: reused if built, else built with `make collector` (skip without Go)."""
    if not COLLECTOR.exists():
        if shutil.which("go") is None:
            pytest.skip("collector binary is not built and Go is not installed")
        built = subprocess.run(["make", "collector"], cwd=ROOT, capture_output=True, text=True)
        if built.returncode != 0:
            pytest.fail(f"make collector failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}")
    return COLLECTOR


@pytest.fixture(scope="session")
def collector(
    collector_binary: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Collector]:
    """Stub core + collector with the HMAC key, on free ports."""
    tmp = tmp_path_factory.mktemp("collector")
    raw = tmp / "raw.bin"
    stub_port, http_port, grpc_port, health_port = (free_port() for _ in range(4))
    ports = tmp / "ports.yaml"
    ports.write_text(
        f"extensions:\n  health_check:\n    endpoint: 127.0.0.1:{health_port}\n"
        "receivers:\n  otlp:\n    protocols:\n      grpc:\n"
        f"        endpoint: 127.0.0.1:{grpc_port}\n"
        f"      http:\n        endpoint: 127.0.0.1:{http_port}\n"
        "service:\n  telemetry:\n    metrics:\n      level: none\n"
    )
    env = {
        **os.environ,
        "CTXFLOW_CORE_ENDPOINT": f"http://127.0.0.1:{stub_port}",
        "CTXFLOW_API_KEY": "tests-key",
        "CTXFLOW_HMAC_KEY": HMAC_KEY,
    }
    config = ROOT / "collector"
    started: list[subprocess.Popen[bytes]] = []
    log = tmp / "collector.log"
    try:
        started.append(
            subprocess.Popen(
                [sys.executable, str(STUB), str(stub_port), "--raw", str(raw)],
                stdout=subprocess.DEVNULL,
            )
        )
        wait_port(stub_port)
        with log.open("wb") as log_fh:
            started.append(
                subprocess.Popen(
                    [
                        str(collector_binary),
                        "--config",
                        str(config / "config.gateway.yaml"),
                        "--config",
                        str(config / "generated" / "custody.yaml"),
                        "--config",
                        str(ports),
                    ],
                    env=env,
                    stdout=log_fh,
                    stderr=log_fh,
                )
            )
        wait_port(http_port)
        yield Collector(http_port, raw)
    finally:
        stop(started)
