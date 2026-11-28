"""Minimal MCP server with one tool.

Run it as `ctxflow-instrument python server.py [--http]`, or `python server.py --init [--http]`
(`ctxflow_otel.init()` in process).
"""

import argparse

from opentelemetry import trace
from turn import tool_result

tracer = trace.get_tracer("ctxflow.example.server")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="ctxflow_otel.init() in process")
    parser.add_argument("--port", type=int, default=8765, help="port for --http")
    parser.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    args = parser.parse_args()
    if args.init:
        import ctxflow_otel  # ctxflow (import)

        ctxflow_otel.init()  # ctxflow
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer("ctxflow-example")

    @mcp.tool()
    def lookup(query: str) -> str:
        """Look something up (canned answer)."""
        with tracer.start_as_current_span("tool.lookup") as span:
            span.set_attribute("input.value", query)
            result = tool_result(query)
            span.set_attribute("output.value", result)
            return result

    if args.http:
        mcp.run(transport="streamable-http", host="127.0.0.1", port=args.port, stateless_http=True)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
