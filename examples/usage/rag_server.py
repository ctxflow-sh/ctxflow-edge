"""MCP server with a `search` tool over the knowledge base: remote retrieval.

The tool runs a retrieval span (ids and, in the process, the text) and returns the chunks as JSON.
Run it through the client (`rag_agent.py`), which starts it over stdio.
"""

import importlib
import json
from typing import TYPE_CHECKING

import ctxflow_otel
from corpus import retrieval_span

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP

ctxflow_otel.init()
# Imported after `init()` on purpose: FastMCP binds the transport by name (see agent-mcp/server.py).
mcp: "FastMCP" = importlib.import_module("mcp.server.fastmcp").FastMCP("ctxflow-usage-example")


@mcp.tool()
def search(query: str) -> str:
    """Search the knowledge base; returns a JSON list of `{id, text, score}`."""
    found = retrieval_span(query)
    return json.dumps(
        [
            {"id": c.chunk_id, "text": c.text, "score": round(0.9 - i / 10, 2)}
            for i, c in enumerate(found)
        ]
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
