"""Minimal MCP server with one tool.

Run it as `ctxflow-instrument python server.py [--http]`, or `python server.py --init [--http]`
(`ctxflow_otel.init()` in process).
"""

import argparse

from opentelemetry import trace

tracer = trace.get_tracer("ctxflow.example.server")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="ctxflow_otel.init() in process")
    parser.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    args = parser.parse_args()
    if args.init:
        import ctxflow_otel

        ctxflow_otel.init()
    # Imported after `init()` on purpose: FastMCP binds `stdio_server` by name when imported, and
    # the instrumentation can only replace it if that happens before.
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("ctxflow-example", host="127.0.0.1", port=8765, stateless_http=True)

    @mcp.tool()
    def lookup(query: str) -> str:
        """Look something up (canned answer)."""
        with tracer.start_as_current_span("tool.lookup") as span:
            span.set_attribute("input.value", query)
            result = f"result for {query!r}"
            span.set_attribute("output.value", result)
            return result

    mcp.run(transport="streamable-http" if args.http else "stdio")


if __name__ == "__main__":
    main()
