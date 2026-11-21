"""Minimal agent: one turn that calls the MCP tool inside `conversation(...)`.

Run it as `ctxflow-instrument python client.py stdio` (it spawns the server) or
`ctxflow-instrument python client.py http` (the server must already run with `--http`).
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from ctxflow_otel import conversation
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.message import SessionMessage
from mcp.types import TextContent
from opentelemetry import trace

HTTP_URL = "http://127.0.0.1:8765/mcp"
tracer = trace.get_tracer("ctxflow.example.client")


async def call_tool(
    read: MemoryObjectReceiveStream[SessionMessage | Exception],
    write: MemoryObjectSendStream[SessionMessage],
) -> str:
    """Open a session over the given streams and call `lookup` once."""
    async with ClientSession(read, write) as session:
        await session.initialize()
        result = await session.call_tool("lookup", {"query": "refund policy"})
        block = result.content[0]
        return block.text if isinstance(block, TextContent) else ""


async def run(transport: str) -> None:
    """One agent turn: span + baggage identity + one MCP tool call."""
    with (
        conversation("conv-42", user_id="user-7", session_id="sess-1", turn=3),
        tracer.start_as_current_span("agent.turn"),
    ):
        if transport == "stdio":
            server = Path(__file__).with_name("server.py")
            # `stdio_client` passes only a small default environment: forward the OTEL_* and
            # CTXFLOW_* variables. A stdio server is killed when the client closes, so export
            # fast (default batch delay is 5 s and would lose the last spans).
            env = {k: v for k, v in os.environ.items() if k.startswith(("OTEL_", "CTXFLOW_"))}
            env.setdefault("OTEL_BSP_SCHEDULE_DELAY", "200")
            params = StdioServerParameters(
                command="ctxflow-instrument", args=[sys.executable, str(server)], env=env
            )
            async with stdio_client(params) as (read, write):
                print(await call_tool(read, write))
        else:
            async with streamablehttp_client(HTTP_URL) as (read, write, _):
                print(await call_tool(read, write))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("transport", choices=["stdio", "http"])
    asyncio.run(run(parser.parse_args().transport))


if __name__ == "__main__":
    main()
