"""MCP server with a `search` tool over the knowledge base: remote retrieval.

The tool runs a retrieval span (ids and, in the process, the text) and returns the chunks as JSON.
Run it through the client (`rag_agent.py`), which starts it over stdio.
"""

import json

import ctxflow_otel
from corpus import retrieval_span
from mcp.server.mcpserver import MCPServer

ctxflow_otel.init()
mcp = MCPServer("ctxflow-usage-example")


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
