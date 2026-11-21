"""Minimal agent: one turn that calls the MCP tool inside `conversation(...)`.

Run it as `ctxflow-instrument python client.py stdio` (it spawns the server) or
`ctxflow-instrument python client.py http` (the server must already run with `--http`).
"""

import argparse
import asyncio
import sys
from pathlib import Path

import ctxflow_otel
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from ctxflow_otel import conversation
from ctxflow_otel.mcp import child_env
from mcp import ClientSession, StdioServerParameters
from mcp.client import stdio, streamable_http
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


# Access the transports as module attributes (not `from ... import stdio_client`): the
# instrumentation replaces them in their module, so a name imported before `init()` would be stale.


async def run(transport: str, use_init: bool) -> None:
    """One agent turn: span + baggage identity + one MCP tool call."""
    with (
        conversation("conv-42", user_id="user-7", session_id="sess-1", turn=3),
        tracer.start_as_current_span("agent.turn"),
    ):
        if transport == "stdio":
            server = Path(__file__).with_name("server.py")
            # `child_env` forwards OTEL_*/CTXFLOW_* (secrets too: trusted server only) and sets a
            # short export delay/timeout: on close the SDK waits 2 s, then SIGTERMs the server.
            params = StdioServerParameters(
                command=sys.executable if use_init else "ctxflow-instrument",
                args=[str(server), "--init"] if use_init else [sys.executable, str(server)],
                env=child_env("agent-mcp-server"),
            )
            async with stdio.stdio_client(params) as (read, write):
                print(await call_tool(read, write))
        else:
            async with streamable_http.streamablehttp_client(HTTP_URL) as (read, write, _):
                print(await call_tool(read, write))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="ctxflow_otel.init() in process")
    parser.add_argument("transport", choices=["stdio", "http"])
    args = parser.parse_args()
    if args.init:
        ctxflow_otel.init()
    asyncio.run(run(args.transport, args.init))


if __name__ == "__main__":
    main()
