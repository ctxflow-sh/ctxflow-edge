"""Local OTLP/HTTP stub, the "core" of the examples.

Decodes protobuf traces and prints one line per span. Optionally appends every span (all
attributes) to a JSONL file and every decompressed request body to a binary file.

Run `python stub.py [port] [--out spans.jsonl] [--raw bodies.bin]`; point the apps (or the
collector exporter) at `http://127.0.0.1:<port>`.
"""

import argparse
import gzip
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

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
    out: ClassVar[str | None] = None
    raw: ClassVar[str | None] = None

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.headers.get("Content-Encoding") == "gzip":  # the collector exporter compresses
            body = gzip.decompress(body)
        if self.raw is not None:  # decompressed request bodies, for byte-level searches
            with open(self.raw, "ab") as raw_fh:
                raw_fh.write(body)
        request = ExportTraceServiceRequest.FromString(body)
        records: list[dict[str, object]] = []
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
                    records.append(
                        {
                            "service": service,
                            "name": span.name,
                            "trace": span.trace_id.hex(),
                            "attributes": attrs,
                            "events": [
                                {a.key: render(a.value) for a in e.attributes} for e in span.events
                            ],
                        }
                    )
        if self.out is not None:
            with open(self.out, "a", encoding="utf-8") as fh:
                fh.writelines(json.dumps(r) + "\n" for r in records)
        payload = ExportTraceServiceResponse().SerializeToString()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        """Silence the default access log."""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("port", nargs="?", type=int, default=4318)
    parser.add_argument("--out", help="append every span as one JSON line to this file")
    parser.add_argument("--raw", help="append every decompressed request body to this file")
    args = parser.parse_args()
    Handler.out = args.out
    Handler.raw = args.raw
    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
