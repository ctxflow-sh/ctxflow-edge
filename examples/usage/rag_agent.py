"""RAG agent turn with usage analytics in the SDK, with no worker.

`python rag_agent.py local` retrieves in the agent process (a RETRIEVER span).
`python rag_agent.py mcp` retrieves through an MCP server (`rag_server.py`, stdio): the agent sees
the chunks only as the tool result, and still scores them.

Telemetry goes where `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS` say. With the
default `CTXFLOW_CUSTODY=off` the text leaves and chunk ids leave as stored; with
`CTXFLOW_CUSTODY=on` the text never leaves the process, and set `CTXFLOW_HMAC_KEY` too: chunk ids
and the usage span then exist only keyed. The answer is composed from two of the three chunks,
so the third one is "retrieved but ignored".
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import ctxflow_otel
import ctxflow_semconv as sc
from corpus import retrieval_span
from ctxflow_otel.mcp import child_env
from mcp import ClientSession, StdioServerParameters
from mcp.client import stdio
from mcp.types import TextContent
from opentelemetry import trace

QUESTION = "What is the refund policy and how long does shipping take?"
ANSWER = (
    "Refunds are accepted within 30 days of purchase with the original receipt. "
    "Standard shipping takes three to five business days within the country."
)
tracer = trace.get_tracer("ctxflow.example.usage.agent")

Search = Callable[[str], Awaitable[str]]


def answer_with_model(context: str) -> str:
    """A fake model call: an LLM span whose output is the (canned) answer."""
    with tracer.start_as_current_span("chat fake-model") as llm:
        llm.set_attribute("openinference.span.kind", "LLM")
        llm.set_attribute("gen_ai.operation.name", "chat")
        llm.set_attribute("gen_ai.request.model", "fake-model")
        llm.set_attribute("llm.input_messages.0.message.content", f"{QUESTION}\n{context}")
        llm.set_attribute("llm.output_messages.0.message.content", ANSWER)
        return ANSWER


async def run_turn(search: Search | None) -> str:
    """One turn: retrieve (locally or through `search`), answer, set the answer on the root."""
    with tracer.start_as_current_span(sc.AGENT_TURN_SPAN) as turn:
        turn.set_attribute("openinference.span.kind", "AGENT")
        turn.set_attribute("input.value", QUESTION)
        if search is None:
            context = "\n".join(c.text for c in retrieval_span(QUESTION))
        else:
            with tracer.start_as_current_span(f"{sc.OPERATION_EXECUTE_TOOL} search") as tool:
                tool.set_attribute("openinference.span.kind", "TOOL")
                tool.set_attribute(sc.TOOL_NAME, "search")
                tool.set_attribute(sc.RETRIEVAL_TOOL, True)  # its result lists retrieved items
                tool.set_attribute("input.value", QUESTION)
                context = await search(QUESTION)
                tool.set_attribute("output.value", context)  # what the agent received
        answer = answer_with_model(context)
        turn.set_attribute("output.value", answer)
        return answer


async def run_mcp() -> str:
    """Start the MCP server over stdio and run the turn with its `search` tool."""
    server = Path(__file__).with_name("rag_server.py")
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(server)],
        env={**child_env("usage-rag-server"), "PYTHONPATH": str(server.parent)},
    )
    async with stdio.stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def search(query: str) -> str:
            result = await session.call_tool("search", {"query": query})
            block = result.content[0]
            return block.text if isinstance(block, TextContent) else ""

        return await run_turn(search)


def main() -> None:
    """Parse the mode, install the SDK and run one turn."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["local", "mcp"])
    parser.add_argument("--conversation", default="conv-usage-1")
    args = parser.parse_args()
    provider = ctxflow_otel.init()
    with ctxflow_otel.conversation(
        args.conversation, user_id="user-7", session_id="sess-1", turn=1
    ):
        print(asyncio.run(run_turn(None) if args.mode == "local" else run_mcp()))
    provider.shutdown()


if __name__ == "__main__":
    main()
