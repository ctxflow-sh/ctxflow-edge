"""Example agent: one turn (agent span, LLM-like spans, two MCP tool calls) with identity.

Level 0 (no ctxflow code in the client; the app sets identity with the plain OTel baggage API):
    ctxflow-instrument python client.py stdio
Level 1 (`--init`: lines marked `# ctxflow` are the whole integration):
    python client.py --init stdio
For `http` the server must already run with `--http`.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp import ClientSession, StdioServerParameters
from mcp.client import stdio, streamable_http
from mcp.shared.message import SessionMessage
from mcp.types import TextContent
from opentelemetry import baggage, context
from turn import run_turn

HTTP_URL = "http://127.0.0.1:8765/mcp"
IDENTITY = {
    "gen_ai.conversation.id": "conv-42",
    "user.id": "user-7",
    "session.id": "sess-1",
    "ctxflow.turn": "3",
}


@contextmanager
def baggage_identity() -> Iterator[None]:
    """The app's own propagation of identity: plain OTel baggage, no ctxflow."""
    ctx = context.get_current()
    for key, value in IDENTITY.items():
        ctx = baggage.set_baggage(key, value, ctx)
    token = context.attach(ctx)
    try:
        yield
    finally:
        context.detach(token)


def child_env() -> dict[str, str]:
    """`stdio_client` hands the child a minimal env: forward the telemetry settings."""
    env = {k: v for k, v in os.environ.items() if k.startswith(("OTEL_", "CTXFLOW_"))}
    env["OTEL_SERVICE_NAME"] = "agent-mcp-server"
    env.setdefault("OTEL_BSP_SCHEDULE_DELAY", "200")  # the server is killed 2 s after stdin closes
    return env


async def run_session(
    read: MemoryObjectReceiveStream[SessionMessage | Exception],
    write: MemoryObjectSendStream[SessionMessage],
) -> str:
    """Open a session over the given streams and run one turn."""
    async with ClientSession(read, write) as session:
        await session.initialize()

        async def call_tool(query: str) -> str:
            result = await session.call_tool("lookup", {"query": query})
            block = result.content[0]
            return block.text if isinstance(block, TextContent) else ""

        return await run_turn(call_tool)


# Access the transports as module attributes (not `from ... import stdio_client`): the
# instrumentation replaces them in their module, so a name imported before init is stale.


async def run(transport: str, identity: AbstractContextManager[object]) -> None:
    """Run the turn inside the identity context."""
    with identity:
        if transport == "stdio":
            server = Path(__file__).with_name("server.py")
            use_init = "--init" in sys.argv
            params = StdioServerParameters(
                command=sys.executable if use_init else "ctxflow-instrument",
                args=[str(server), "--init"] if use_init else [sys.executable, str(server)],
                env=child_env(),
            )
            async with stdio.stdio_client(params) as (read, write):
                print(await run_session(read, write))
        else:
            async with streamable_http.streamablehttp_client(HTTP_URL) as (read, write, _):
                print(await run_session(read, write))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="ctxflow_otel.init() in process")
    parser.add_argument("transport", choices=["stdio", "http"])
    args = parser.parse_args()
    identity: AbstractContextManager[object] = baggage_identity()
    if args.init:
        import ctxflow_otel  # ctxflow (import)

        ctxflow_otel.init()  # ctxflow
        identity = ctxflow_otel.conversation(
            "conv-42", user_id="user-7", session_id="sess-1", turn=3
        )  # ctxflow
    asyncio.run(run(args.transport, identity))


if __name__ == "__main__":
    main()
