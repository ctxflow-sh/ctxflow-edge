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
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
WARMUP = 30


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile of `values`."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * len(ordered)) - 1))]


async def measure(mode: str, turns: int) -> list[float]:
    """Run warm-up + `turns` turns in this process; return per-turn wall time in ms."""
    if mode == "on":
        import ctxflow_otel

        ctxflow_otel.init()
    # Imported after `init()`: FastMCP/MCP transports must be bound after the instrumentation.
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import TextContent
    from opentelemetry import trace
    from turn import run_turn

    tool_tracer = trace.get_tracer("ctxflow.example.server")
    mcp = FastMCP("bench")

    @mcp.tool()
    def lookup(query: str) -> str:
        """Canned answer."""
        with tool_tracer.start_as_current_span("tool.lookup") as span:
            span.set_attribute("input.value", query)
            result = f"result for {query!r}"
            span.set_attribute("output.value", result)
            return result

    times: list[float] = []
    async with create_connected_server_and_client_session(mcp._mcp_server) as session:

        async def call_tool(query: str) -> str:
            result = await session.call_tool("lookup", {"query": query})
            block = result.content[0]
            return block.text if isinstance(block, TextContent) else ""

        for i in range(WARMUP + turns):
            start = time.perf_counter()
            if mode == "on":
                with ctxflow_otel.conversation(f"conv-{i}", user_id="u", session_id="s", turn=i):
                    await run_turn(call_tool)
            else:
                await run_turn(call_tool)
            elapsed = (time.perf_counter() - start) * 1000
            if i >= WARMUP:
                times.append(elapsed)
    if mode == "on":
        from opentelemetry.sdk.trace import TracerProvider

        provider = trace.get_tracer_provider()
        assert isinstance(provider, TracerProvider)
        provider.shutdown()
    return times


def child(mode: str, turns: int) -> None:
    """Entry of a measuring process: print the timings as JSON."""
    print(json.dumps(asyncio.run(measure(mode, turns))))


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
    }
    samples: dict[str, list[float]] = {"off": [], "on": []}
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
                samples[mode] += json.loads(done.stdout.splitlines()[-1])
    finally:
        stub.terminate()
        stub.wait(timeout=10)
    off, on = samples["off"], samples["on"]
    print(
        f"turns per mode: {len(off)} ({args.rounds} rounds x {args.turns}, after {WARMUP} warm-up)"
    )
    print("| metric | no OTel | ctxflow init() | delta ms | delta % |")
    print("|---|---|---|---|---|")
    for label, fn in (
        ("p50", lambda v: percentile(v, 0.5)),
        ("p95", lambda v: percentile(v, 0.95)),
        ("mean", statistics.fmean),
    ):
        a, b = fn(off), fn(on)
        print(f"| {label} | {a:.3f} ms | {b:.3f} ms | {b - a:+.3f} | {(b - a) / a * 100:+.1f} % |")
    print(f"\nCPU: {cpu_name()} ({os.cpu_count()} threads)")
    print(f"Python: {platform.python_version()} on {platform.system()} {platform.release()}")
    pkgs = ("ctxflow-otel", "opentelemetry-sdk", "mcp", "openinference-instrumentation-mcp")
    print("Versions: " + ", ".join(f"{p} {version(p)}" for p in pkgs))


if __name__ == "__main__":
    main()
