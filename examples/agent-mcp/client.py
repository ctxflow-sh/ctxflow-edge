"""Example agent: one turn (agent span, LLM-like spans, two MCP tool calls) with identity.

Level 0 (no ctxflow-specific code in the client; the app propagates identity with the standard
OTel baggage API):
    ctxflow-instrument python client.py stdio
Level 1 (`--init`: the lines marked `# ctxflow` are the whole integration):
    python client.py --init stdio
For `http` the server must already run with `--http` (default URL below, `--url` to change it).
For `stdio`, the telemetry settings are forwarded to the server with `child_env` (glue for any
stdio MCP server; it is not part of the integration lines).
"""

import argparse
import asyncio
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
USER_ID = "user-7"
SESSION_ID = "sess-1"
TURN = 3


@contextmanager
def baggage_identity(conversation_id: str) -> Iterator[None]:
    """The app's own propagation of identity: plain OTel baggage, no ctxflow."""
    values = {
        "gen_ai.conversation.id": conversation_id,
        "user.id": USER_ID,
        "session.id": SESSION_ID,
        "ctxflow.turn": str(TURN),
    }
    ctx = context.get_current()
    for key, value in values.items():
        ctx = baggage.set_baggage(key, value, ctx)
    token = context.attach(ctx)
    try:
        yield
    finally:
        context.detach(token)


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


async def run(
    transport: str, url: str, use_init: bool, identity: AbstractContextManager[object]
) -> None:
    """Run the turn inside the identity context."""
    with identity:
        if transport == "stdio":
            from ctxflow_otel.mcp import child_env

            server = Path(__file__).with_name("server.py")
            params = StdioServerParameters(
                command=sys.executable if use_init else "ctxflow-instrument",
                args=[str(server), "--init"] if use_init else [sys.executable, str(server)],
                env=child_env("agent-mcp-server"),
            )
            async with stdio.stdio_client(params) as (read, write):
                print(await run_session(read, write))
        else:
            async with streamable_http.streamablehttp_client(url) as (read, write, _):
                print(await run_session(read, write))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="ctxflow_otel.init() in process")
    parser.add_argument("--url", default=HTTP_URL, help="MCP server URL for `http`")
    parser.add_argument("--conversation", default="conv-42", help="conversation id of the turn")
    parser.add_argument("transport", choices=["stdio", "http"])
    args = parser.parse_args()
    identity: AbstractContextManager[object] = baggage_identity(args.conversation)
    if args.init:
        import ctxflow_otel  # ctxflow (import)

        ctxflow_otel.init()  # ctxflow
        identity = ctxflow_otel.conversation(
            args.conversation, user_id=USER_ID, session_id=SESSION_ID, turn=TURN
        )  # ctxflow
    asyncio.run(run(args.transport, args.url, args.init, identity))


if __name__ == "__main__":
    main()
