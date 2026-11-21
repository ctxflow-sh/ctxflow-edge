"""End-to-end check of the Python SDK: example agent + MCP server -> real ctxflow collector -> stub.

Runs the same turn at two integration levels:
  (a) 0 lines:  `ctxflow-instrument python client.py stdio` (the server too)
  (b) <= 2 lines: `python client.py --init stdio` (`ctxflow_otel.init()` + `conversation()`)
and checks, on what reaches the stub ("core"): identity on every span of the turn, no content key.

Needs the collector binary (`make collector`). Run from the repo root:
`uv run python examples/agent-mcp/run_check.py`.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ctxflow_semconv import CUSTODY_HMAC_PREFIX, CUSTODY_LEN_PREFIX, is_content_key
from turn import SECRET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
COLLECTOR = ROOT / "collector" / "build" / "ctxflow-collector"
IDENTITY = ("session.id", "gen_ai.conversation.id", "user.id", "ctxflow.turn")
EXPECTED = {"agent.turn": 1, "llm.plan": 1, "llm.answer": 1, "tool.lookup": 2}
SERVICES = {"agent.turn": "agent-mcp-client", "tool.lookup": "agent-mcp-server"}
MARKER = "# ctxflow"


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


def read_spans(path: Path) -> list[dict[str, object]]:
    """Spans the stub wrote so far."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def attrs_of(span: dict[str, object]) -> dict[str, str]:
    """The attribute map of one stub record."""
    raw = span["attributes"]
    assert isinstance(raw, dict)
    return {str(k): str(v) for k, v in raw.items()}


def count_client_lines() -> tuple[int, int]:
    """(call lines, import lines) that `--init` adds to client.py, counted by marker."""
    marked = [
        ln
        for ln in (HERE / "client.py").read_text("utf-8").splitlines()
        if ln.rstrip().endswith((MARKER, MARKER + " (import)"))
    ]
    imports = sum("(import)" in ln for ln in marked)
    return len(marked) - imports, imports


@dataclass
class Result:
    """Outcome of one level."""

    level: str
    total: int
    turn_spans: int
    turn_complete: bool
    identity_ok: int
    all_identity_ok: int
    content_keys: list[str]
    secret_leaks: int
    custody_keys: int
    services_ok: bool

    @property
    def passed(self) -> bool:
        """All checks of the spec hold."""
        return (
            self.turn_complete
            and self.identity_ok == self.turn_spans
            and not self.content_keys
            and self.secret_leaks == 0
            and self.services_ok
        )


def analyze(level: str, spans: list[dict[str, object]]) -> Result:
    """Apply the checks to what reached the stub."""
    named = [s for s in spans if s["name"] in EXPECTED]
    counts = {n: sum(s["name"] == n for s in named) for n in EXPECTED}
    complete = all(counts[n] == c for n, c in EXPECTED.items())
    has_identity = [all(k in attrs_of(s) for k in IDENTITY) for s in spans]
    named_ok = sum(all(k in attrs_of(s) for k in IDENTITY) for s in named)
    content: list[str] = []
    custody = 0
    for s in spans:
        attributes = attrs_of(s)
        event_attrs = s["events"]
        assert isinstance(event_attrs, list)
        keys = list(attributes) + [str(k) for e in event_attrs for k in e]
        content += [k for k in keys if is_content_key(k)]
        custody += sum(k.startswith((CUSTODY_HMAC_PREFIX, CUSTODY_LEN_PREFIX)) for k in keys)
    leaks = sum(SECRET in json.dumps(s) for s in spans)
    services = all(s["service"] == SERVICES[str(s["name"])] for s in named if s["name"] in SERVICES)
    return Result(
        level,
        len(spans),
        len(named),
        complete,
        named_ok,
        sum(has_identity),
        sorted(set(content)),
        leaks,
        custody,
        services,
    )


def run_level(level: str, argv: list[str], env: dict[str, str], out: Path) -> Result:
    """Run one client command, wait for the spans to reach the stub, analyze them."""
    out.write_text("")
    proc = subprocess.run(argv, cwd=HERE, env=env, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"{level}: client failed\n{proc.stderr[-2000:]}")
    expected = sum(EXPECTED.values())
    end = time.monotonic() + 15
    while time.monotonic() < end:
        spans = read_spans(out)
        if sum(s["name"] in EXPECTED for s in spans) >= expected:
            time.sleep(1.0)  # let the rest of the spans (MCP library spans) arrive
            break
        time.sleep(0.2)
    return analyze(level, read_spans(out))


def main() -> int:
    if not COLLECTOR.exists():
        print("collector not built: run `make collector`", file=sys.stderr)
        return 2
    venv_bin = Path(sys.executable).parent
    stub_port, http_port, grpc_port, health_port = (free_port() for _ in range(4))
    hmac_key = secrets.token_hex(24)
    tmp = Path(tempfile.mkdtemp(prefix="ctxflow-check-"))
    out = tmp / "spans.jsonl"
    # Third config: only moves the collector off the default ports (confmap merges the maps).
    ports = tmp / "ports.yaml"
    ports.write_text(
        f"extensions:\n  health_check:\n    endpoint: 127.0.0.1:{health_port}\n"
        "receivers:\n  otlp:\n    protocols:\n      grpc:\n"
        f"        endpoint: 127.0.0.1:{grpc_port}\n"
        f"      http:\n        endpoint: 127.0.0.1:{http_port}\n"
        "service:\n  telemetry:\n    metrics:\n      level: none\n"
    )
    procs: list[subprocess.Popen[bytes]] = []
    try:
        procs.append(
            subprocess.Popen(
                [sys.executable, str(HERE / "stub.py"), str(stub_port), "--out", str(out)],
                stdout=subprocess.DEVNULL,
            )
        )
        collector_env = {
            **os.environ,
            "CTXFLOW_CORE_ENDPOINT": f"http://127.0.0.1:{stub_port}",
            "CTXFLOW_API_KEY": "check-key",
            "CTXFLOW_HMAC_KEY": hmac_key,
        }
        procs.append(
            subprocess.Popen(
                [
                    str(COLLECTOR),
                    "--config",
                    str(ROOT / "collector" / "config.gateway.yaml"),
                    "--config",
                    str(ROOT / "collector" / "generated" / "custody.yaml"),
                    "--config",
                    str(ports),
                ],
                env=collector_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        )
        wait_port(stub_port)
        wait_port(http_port)
        app_env = {
            **os.environ,
            "PATH": f"{venv_bin}{os.pathsep}{os.environ['PATH']}",
            "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{http_port}",
            "OTEL_SERVICE_NAME": "agent-mcp-client",
            "OTEL_BSP_SCHEDULE_DELAY": "200",
            "CTXFLOW_HMAC_KEY": hmac_key,
        }
        py = sys.executable
        results = [
            run_level(
                "0 lines: ctxflow-instrument",
                [str(venv_bin / "ctxflow-instrument"), py, "client.py", "stdio"],
                app_env,
                out,
            ),
            run_level("<=2 lines: --init", [py, "client.py", "--init", "stdio"], app_env, out),
        ]
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    calls, imports = count_client_lines()
    added = {
        "0 lines: ctxflow-instrument": "0",
        "<=2 lines: --init": f"{calls} (+{imports} import)",
    }
    print(f"expected turn spans: {EXPECTED}  (identity keys: {', '.join(IDENTITY)})")
    for r in results:
        print(f"\n[{r.level}]  client lines added: {added[r.level]}")
        print(
            f"  spans at core: {r.total} (turn spans: {r.turn_spans}, complete: {r.turn_complete})"
        )
        print(f"  identity on turn spans: {r.identity_ok}/{r.turn_spans}")
        print(f"  identity on all spans (incl. MCP library spans): {r.all_identity_ok}/{r.total}")
        print(f"  content keys at core: {len(r.content_keys)} {r.content_keys}")
        print(f"  spans with the secret prompt in clear: {r.secret_leaks}")
        print(f"  ctxflow.custody.* keys: {r.custody_keys}")
        print(f"  spans from the right service: {r.services_ok}")
        print(f"  => {'PASS' if r.passed else 'FAIL'}")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
