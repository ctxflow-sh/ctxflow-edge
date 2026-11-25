"""Per-turn overhead of the ctxflow SDK: the same turn with no OTel and with `ctxflow_otel.init()`.

The turn is `turn.run_turn` (agent span, 2 LLM-like spans with content, 2 MCP tool calls over an
in-memory MCP transport, server tool spans included). "off": OTel API only (no-op tracer, no SDK,
no instrumentation, no identity). "on": `init()` (identity, custody with HMAC, MCP propagation,
BatchSpanProcessor exporting to a local stub) and `conversation()` per turn.

Run from the repo root: `uv run python examples/agent-mcp/bench.py [--turns 200]`.
Each mode runs in its own process (the OTel provider is global); modes alternate for `--rounds`.
"""

import argparse
import asyncio
import json
import os
import platform
import secrets
import socket
import statistics
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider

HERE = Path(__file__).resolve().parent
WARMUP = 30


@dataclass
class Round:
    """Result of one measuring process."""

    times: list[float]  # per-turn wall time, ms
    cpu_ms_per_turn: float
    exports: int


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile of `values`."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * len(ordered)) - 1))]


async def measure(mode: str, turns: int) -> Round:
    """Run warm-up + `turns` turns in this process.

    Returns the per-turn wall times (ms), the process CPU ms per turn over the measured window
    (all threads, including the final `force_flush`) and the number of OTLP exports in it.
    """
    exports = [0]
    if mode == "on":
        import ctxflow_otel
        from opentelemetry.exporter.otlp.proto.http import trace_exporter

        original = trace_exporter.OTLPSpanExporter.export

        def counting(
            self: trace_exporter.OTLPSpanExporter, spans: Sequence[ReadableSpan]
        ) -> object:
            exports[0] += 1
            return original(self, spans)

        setattr(trace_exporter.OTLPSpanExporter, "export", counting)  # noqa: B010
        ctxflow_otel.init()
    # Imported after `init()`: FastMCP/MCP transports must be bound after the instrumentation.
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import TextContent
    from opentelemetry import trace
    from turn import run_turn, tool_result

    tool_tracer = trace.get_tracer("ctxflow.example.server")
    mcp = FastMCP("bench")

    @mcp.tool()
    def lookup(query: str) -> str:
        """Canned answer."""
        with tool_tracer.start_as_current_span("tool.lookup") as span:
            span.set_attribute("input.value", query)
            result = tool_result(query)
            span.set_attribute("output.value", result)
            return result

    times: list[float] = []
    cpu_start = 0.0
    exports_start = 0
    async with create_connected_server_and_client_session(mcp._mcp_server) as session:

        async def call_tool(query: str) -> str:
            result = await session.call_tool("lookup", {"query": query})
            block = result.content[0]
            return block.text if isinstance(block, TextContent) else ""

        for i in range(WARMUP + turns):
            if i == WARMUP:
                cpu_start, exports_start = time.process_time(), exports[0]
            start = time.perf_counter()
            if mode == "on":
                with ctxflow_otel.conversation(f"conv-{i}", user_id="u", session_id="s", turn=i):
                    await run_turn(call_tool)
            else:
                await run_turn(call_tool)
            elapsed = (time.perf_counter() - start) * 1000
            if i >= WARMUP:
                times.append(elapsed)
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.force_flush()
    cpu_ms = (time.process_time() - cpu_start) * 1000 / turns
    window_exports = exports[0] - exports_start
    if isinstance(provider, TracerProvider):
        provider.shutdown()
    return Round(times, cpu_ms, window_exports)


def child(mode: str, turns: int) -> None:
    """Entry of a measuring process: print the timings as JSON."""
    print(json.dumps(asdict(asyncio.run(measure(mode, turns)))))


def free_port() -> int:
    """A port that is free right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def cpu_name() -> str:
    """CPU model from /proc/cpuinfo (falls back to the platform string)."""
    try:
        for line in Path("/proc/cpuinfo").read_text("utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--turns", type=int, default=200)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--child", choices=["off", "on"])
    args = parser.parse_args()
    if args.child:
        child(args.child, args.turns)
        return
    port = free_port()
    stub = subprocess.Popen(
        [sys.executable, str(HERE / "stub.py"), str(port)], stdout=subprocess.DEVNULL
    )
    env = {
        **os.environ,
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{port}",
        "OTEL_SERVICE_NAME": "agent-bench",
        "CTXFLOW_HMAC_KEY": secrets.token_hex(24),
        "CTXFLOW_CUSTODY": "on",  # the measured mode: custody with HMAC (the default is `off`)
    }
    rounds: dict[str, list[Round]] = {"off": [], "on": []}
    try:
        time.sleep(0.5)
        for _ in range(args.rounds):
            for mode in ("off", "on"):
                done = subprocess.run(
                    [sys.executable, __file__, "--child", mode, "--turns", str(args.turns)],
                    cwd=HERE,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                rounds[mode].append(Round(**json.loads(done.stdout.splitlines()[-1])))
    finally:
        stub.terminate()
        stub.wait(timeout=10)

    def times(mode: str) -> list[list[float]]:
        return [r.times for r in rounds[mode]]

    def spread(mode: str, q: float) -> str:
        values = [percentile(t, q) for t in times(mode)]
        return f"{min(values):.3f}-{max(values):.3f}"

    pooled = {m: [x for t in times(m) for x in t] for m in rounds}
    off, on = pooled["off"], pooled["on"]
    print(
        f"turns per mode: {len(off)} ({args.rounds} rounds x {args.turns}, after {WARMUP} warm-up)"
    )
    print("| metric | no OTel | ctxflow | delta ms | delta % | per-round range off / on (ms) |")
    print("|---|---|---|---|---|---|")
    for label, q in (("p50", 0.5), ("p95", 0.95)):
        a, b = percentile(off, q), percentile(on, q)
        print(
            f"| {label} | {a:.3f} ms | {b:.3f} ms | {b - a:+.3f} | {(b - a) / a * 100:+.1f} % "
            f"| {spread('off', q)} / {spread('on', q)} |"
        )
    a, b = statistics.fmean(off), statistics.fmean(on)
    print(f"| mean | {a:.3f} ms | {b:.3f} ms | {b - a:+.3f} | {(b - a) / a * 100:+.1f} % | |")
    cpu = {m: statistics.fmean(r.cpu_ms_per_turn for r in rounds[m]) for m in rounds}
    n_exports = [r.exports for r in rounds["on"]]
    print(
        f"\nProcess CPU per turn (all threads, incl. final force_flush): "
        f"no OTel {cpu['off']:.3f} ms, "
        f"ctxflow {cpu['on']:.3f} ms, delta {cpu['on'] - cpu['off']:+.3f} ms"
    )
    print(f"OTLP exports in the measured window (per round, {args.turns} turns): {n_exports}")
    print(f"\nCPU: {cpu_name()} ({os.cpu_count()} threads)")
    print(f"Python: {platform.python_version()} on {platform.system()} {platform.release()}")
    pkgs = ("ctxflow-otel", "opentelemetry-sdk", "mcp", "openinference-instrumentation-mcp")
    print("Versions: " + ", ".join(f"{p} {version(p)}" for p in pkgs))


if __name__ == "__main__":
    main()
