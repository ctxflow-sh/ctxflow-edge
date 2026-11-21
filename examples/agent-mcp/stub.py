"""Local OTLP/HTTP stub: decode protobuf traces and print one line per span.

Run `python stub.py [port]`; point the apps at it with
`OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318`.
"""

import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue

IDENTITY = ("session.id", "gen_ai.conversation.id", "user.id", "ctxflow.turn")


def render(value: AnyValue) -> str:
    """Printable form of an OTLP attribute value."""
    kind = value.WhichOneof("value")
    return "" if kind is None else str(getattr(value, kind))


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        request = ExportTraceServiceRequest.FromString(body)
        for resource_spans in request.resource_spans:
            service = next(
                (
                    a.value.string_value
                    for a in resource_spans.resource.attributes
                    if a.key == "service.name"
                ),
                "?",
            )
            for scope_spans in resource_spans.scope_spans:
                for span in scope_spans.spans:
                    attrs = {a.key: render(a.value) for a in span.attributes}
                    identity = {k: attrs.get(k, "<missing>") for k in IDENTITY}
                    print(
                        f"service={service} span={span.name} trace={span.trace_id.hex()} "
                        f"span_id={span.span_id.hex()} parent={span.parent_span_id.hex() or '-'} "
                        f"{identity}",
                        flush=True,
                    )
        payload = ExportTraceServiceResponse().SerializeToString()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        """Silence the default access log."""


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 4318
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
