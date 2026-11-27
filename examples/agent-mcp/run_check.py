"""End-to-end check of the Python SDK: example agent + MCP server -> (collector) -> stub "core".

Each scenario is one turn, with its own stub (and collector), output files and conversation id:

  path:      `collector`        app -> real ctxflow collector (default gateway config) -> stub
             `direct`           app -> stub
  transport: stdio | HTTP streamable (server `--http` on a free port)
  level:     0 lines (`ctxflow-instrument python client.py`) | `--init` (init() + conversation())

A scenario passes only if, on what reaches the stub: all 5 spans of the turn are there in one
trace, every span has the identity VALUES the client set, and every content attribute set by the
turn arrives with its value as the app set it (ADR-016: content leaves as it is), and the marker
string of the prompt is in the raw request bytes.

Needs the collector binary (`make collector`). Run from the repo root:
`uv run python examples/agent-mcp/run_check.py`.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ctxflow_otel.mcp import native_propagation
from ctxflow_semconv import USAGE_SPAN_NAME
from turn import QUERIES, SECRET, expected_content

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
COLLECTOR = ROOT / "collector" / "build" / "ctxflow-collector"
EXPECTED = {"agent.turn": 1, "llm.plan": 1, "llm.answer": 1, "tool.lookup": 2}
SERVICES = {
    "agent.turn": "agent-mcp-client",
    "llm.plan": "agent-mcp-client",
    "llm.answer": "agent-mcp-client",
    "tool.lookup": "agent-mcp-server",
}
USER_ID, SESSION_ID, TURN = "user-7", "sess-1", "3"
PATHS = ("collector", "direct")
MARKER = "# ctxflow"
MCP_CALLS = ("MCP send tools/call lookup", "tools/call lookup")


def free_port() -> int:
    """A port that is free right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_port(port: int, timeout: float = 15.0) -> None:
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


def count_lines(path: Path) -> tuple[int, int]:
    """(call lines, import lines) tagged with the manual marker `# ctxflow` in a source file."""
    marked = [
        ln
        for ln in path.read_text("utf-8").splitlines()
        if ln.rstrip().endswith((MARKER, MARKER + " (import)"))
    ]
    imports = sum("(import)" in ln for ln in marked)
    return len(marked) - imports, imports


def attrs_of(span: dict[str, object]) -> dict[str, str]:
    """The attribute map of one stub record."""
    raw = span["attributes"]
    assert isinstance(raw, dict)
    return {str(k): str(v) for k, v in raw.items()}


@dataclass
class Result:
    """Outcome of one scenario."""

    name: str
    spans: int = 0
    identity_ok: int = 0
    traces: int = 0
    content_ok: int = 0
    secret_hits: int = 0
    raw_bytes: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """No problem found."""
        return not self.problems


def split_usage(
    name: str, spans: list[dict[str, object]]
) -> tuple[list[dict[str, object]], list[str]]:
    """Take `ctxflow.usage` spans out of `spans`; this turn retrieves nothing: none expected."""
    usage = [s for s in spans if s["name"] == USAGE_SPAN_NAME]
    problems = [f"{len(usage)} ctxflow.usage spans, expected 0"] if usage else []
    return [s for s in spans if s["name"] != USAGE_SPAN_NAME], problems


def split_mcp(
    spans: list[dict[str, object]], conv: str, turn_trace: str
) -> tuple[list[dict[str, object]], list[str]]:
    """Take the spans of the MCP SDK itself (mcp 2.x, native) out of `spans` and check them.

    mcp 2.x starts a client span (`MCP send <method>`) and a server span per request; mcp 1.x
    starts none (nothing to take out). Each `tools/call` must appear once per side (no double
    instrumentation), in the turn trace, with the identity of the client. `server/discover` is
    sent when the session opens, outside the turn, so only its identity is checked.
    """
    mcp = [s for s in spans if "mcp.method.name" in attrs_of(s)]
    problems: list[str] = []
    calls = {n: sum(s["name"] == n for s in mcp) for n in MCP_CALLS}
    expected = {n: len(QUERIES) if native_propagation() else 0 for n in MCP_CALLS}
    if calls != expected:
        problems.append(f"MCP spans per tools/call {calls}, expected {expected}")
    for s in mcp:
        attrs = attrs_of(s)
        if attrs.get("gen_ai.conversation.id") != conv or attrs.get("user.id") != USER_ID:
            problems.append(f"{s['name']}: identity is not the client's")
        if attrs["mcp.method.name"] != "server/discover" and s["trace"] != turn_trace:
            problems.append(f"{s['name']}: not in the trace of the turn")
    return [s for s in spans if s not in mcp], problems


def analyze(name: str, conv: str, spans: list[dict[str, object]], raw: bytes) -> Result:
    """Apply every check to what reached the stub."""
    spans, usage_problems = split_usage(name, spans)
    turn = next((s for s in spans if s["name"] == "agent.turn"), None)
    spans, mcp_problems = split_mcp(spans, conv, str(turn["trace"]) if turn else "")
    r = Result(name, spans=len(spans), raw_bytes=len(raw), problems=usage_problems + mcp_problems)
    counts = {n: sum(s["name"] == n for s in spans) for n in EXPECTED}
    if counts != EXPECTED or len(spans) != sum(EXPECTED.values()):
        r.problems.append(f"span set {counts} (total {len(spans)}), expected {EXPECTED}")
    r.traces = len({s["trace"] for s in spans})
    if r.traces != 1:
        r.problems.append(f"{r.traces} trace ids, expected 1")
    want = {
        "session.id": SESSION_ID,
        "gen_ai.conversation.id": conv,
        "user.id": USER_ID,
        "ctxflow.turn": TURN,
    }
    pool = {n: list(c) for n, c in expected_content().items()}
    for s in spans:
        attrs = attrs_of(s)
        sname = str(s["name"])
        if all(attrs.get(k) == v for k, v in want.items()):
            r.identity_ok += 1
        else:
            r.problems.append(
                f"{sname}: identity {[attrs.get(k) for k in want]} != {list(want.values())}"
            )
        if sname in SERVICES and s["service"] != SERVICES[sname]:
            r.problems.append(f"{sname}: service {s['service']}")
        # Content evidence: some expected content set of this span name arrives as set.
        matches = [e for e in pool.get(sname, []) if all(attrs.get(k) == v for k, v in e.items())]
        if matches:
            pool[sname].remove(matches[0])
            r.content_ok += 1
        else:
            r.problems.append(f"{sname}: the content does not match what the turn set")
    r.secret_hits = raw.count(SECRET.encode())
    if not raw:
        r.problems.append("no raw bytes captured")
    if not r.secret_hits:
        r.problems.append("marker not found in the raw request bytes: the content did not leave")
    return r


@dataclass
class Stack:
    """Processes of one scenario: where the app exports to, and the files to read back."""

    endpoint: str
    out: Path
    raw: Path
    collector_log: Path | None


@contextmanager
def pipeline(path: str, tmp: Path, procs: list[subprocess.Popen[bytes]]) -> Iterator[Stack]:
    """Start the stub (and the collector unless `direct`); stop everything on exit."""
    out, raw = tmp / "spans.jsonl", tmp / "raw.bin"
    stub_port = free_port()
    started: list[subprocess.Popen[bytes]] = []
    try:
        started.append(
            subprocess.Popen(
                [
                    sys.executable,
                    str(HERE / "stub.py"),
                    str(stub_port),
                    "--out",
                    str(out),
                    "--raw",
                    str(raw),
                ],
                stdout=subprocess.DEVNULL,
            )
        )
        wait_port(stub_port)
        if path == "direct":
            yield Stack(f"http://127.0.0.1:{stub_port}", out, raw, None)
            return
        http_port, grpc_port, health_port = free_port(), free_port(), free_port()
        # Second config: moves the collector off the default ports (confmap merges the maps).
        ports = tmp / "ports.yaml"
        ports.write_text(
            f"extensions:\n  health_check:\n    endpoint: 127.0.0.1:{health_port}\n"
            "receivers:\n  otlp:\n    protocols:\n      grpc:\n"
            f"        endpoint: 127.0.0.1:{grpc_port}\n"
            f"      http:\n        endpoint: 127.0.0.1:{http_port}\n"
            "service:\n  telemetry:\n    metrics:\n      level: none\n"
        )
        log = tmp / "collector.log"
        env = {
            **os.environ,
            "CTXFLOW_CORE_ENDPOINT": f"http://127.0.0.1:{stub_port}",
            "CTXFLOW_API_KEY": "check-key",
        }
        config = ROOT / "collector"
        with log.open("wb") as log_fh:
            started.append(
                subprocess.Popen(
                    [
                        str(COLLECTOR),
                        "--config",
                        str(config / "config.gateway.yaml"),
                        "--config",
                        str(ports),
                    ],
                    env=env,
                    stdout=log_fh,
                    stderr=log_fh,
                )
            )
        wait_port(http_port)
        yield Stack(f"http://127.0.0.1:{http_port}", out, raw, log)
    finally:
        stop(started)
        procs.clear()


def read_spans(path: Path) -> list[dict[str, object]]:
    """Spans the stub wrote so far."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def run_scenario(path: str, transport: str, init: bool, index: int, venv_bin: Path) -> Result:
    """One turn of the example through one pipeline; returns the analysis."""
    level = "--init" if init else "0 lines"
    name = f"{path} / {transport} / {level}"
    conv = f"conv-{index}"
    tmp = Path(tempfile.mkdtemp(prefix=f"ctxflow-check-{index}-"))
    py = sys.executable
    extra: list[subprocess.Popen[bytes]] = []
    stderr_tail = ""
    with pipeline(path, tmp, extra) as stack:
        env = {
            **os.environ,
            "PATH": f"{venv_bin}{os.pathsep}{os.environ['PATH']}",
            "OTEL_EXPORTER_OTLP_ENDPOINT": stack.endpoint,
            "OTEL_SERVICE_NAME": "agent-mcp-client",
            "OTEL_BSP_SCHEDULE_DELAY": "200",
        }
        client = (
            [py, "client.py", "--init"]
            if init
            else [str(venv_bin / "ctxflow-instrument"), py, "client.py"]
        )
        client += [transport, "--conversation", conv]
        server: subprocess.Popen[bytes] | None = None
        try:
            if transport == "http":
                port = free_port()
                srv = (
                    [py, "server.py", "--init"]
                    if init
                    else [str(venv_bin / "ctxflow-instrument"), py, "server.py"]
                )
                server = subprocess.Popen(
                    [*srv, "--http", "--port", str(port)],
                    cwd=HERE,
                    env={**env, "OTEL_SERVICE_NAME": "agent-mcp-server"},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                wait_port(port)
                client += ["--url", f"http://127.0.0.1:{port}/mcp"]
            done = subprocess.run(
                client, cwd=HERE, env=env, capture_output=True, text=True, timeout=60
            )
            stderr_tail = done.stderr[-1500:]
            end = time.monotonic() + 15
            while time.monotonic() < end and len(read_spans(stack.out)) < sum(EXPECTED.values()):
                time.sleep(0.2)
            time.sleep(1.0)  # catch spans that should NOT be there
        finally:
            if server is not None:
                stop([server])
        spans = read_spans(stack.out)
        raw = stack.raw.read_bytes() if stack.raw.exists() else b""
        result = analyze(name, conv, spans, raw)
        if done.returncode != 0:
            result.problems.append(f"client exit code {done.returncode}")
        if not result.passed:
            log = (
                stack.collector_log.read_text("utf-8", "replace")[-1500:]
                if stack.collector_log
                else ""
            )
            result.problems.append(f"client stderr: {stderr_tail!r}")
            if log:
                result.problems.append(f"collector log tail: {log!r}")
    return result


def main() -> int:
    if not COLLECTOR.exists():
        print("collector not built: run `make collector`", file=sys.stderr)
        return 2
    venv_bin = Path(sys.executable).parent
    results: list[Result] = []
    index = 0
    for path in PATHS:
        for transport in ("stdio", "http"):
            for init in (False, True):
                index += 1
                results.append(run_scenario(path, transport, init, index, venv_bin))
    client_calls, client_imports = count_lines(HERE / "client.py")
    server_calls, server_imports = count_lines(HERE / "server.py")
    print(f"expected spans per turn: {EXPECTED}")
    print(
        "lines tagged `# ctxflow` (manual markers, active only with --init): "
        f"client {client_calls} + {client_imports} import, "
        f"server {server_calls} + {server_imports} import; 0 with ctxflow-instrument"
    )
    print(
        "\n| scenario | spans | identity values | 1 trace | content as set "
        "| marker in raw bytes | result |"
    )
    print("|---|---|---|---|---|---|---|")
    for r in results:
        print(
            f"| {r.name} | {r.spans}/5 | {r.identity_ok}/{r.spans} "
            f"| {'yes' if r.traces == 1 else 'NO'} | {r.content_ok}/{r.spans} "
            f"| {r.secret_hits} ({r.raw_bytes} B) "
            f"| {'PASS' if r.passed else 'FAIL'} |"
        )
    for r in results:
        for problem in r.problems:
            print(f"FAIL {r.name}: {problem}")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
