"""Minimal MCP server with one tool. Run it as `ctxflow-instrument python server.py [--http]`."""

import argparse

from mcp.server.fastmcp import FastMCP
from opentelemetry import trace

mcp = FastMCP("ctxflow-example", host="127.0.0.1", port=8765, stateless_http=True)
tracer = trace.get_tracer("ctxflow.example.server")


@mcp.tool()
def lookup(query: str) -> str:
    """Look something up (canned answer)."""
    with tracer.start_as_current_span("tool.lookup"):
        return f"result for {query!r}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    args = parser.parse_args()
    mcp.run(transport="streamable-http" if args.http else "stdio")


if __name__ == "__main__":
    main()
