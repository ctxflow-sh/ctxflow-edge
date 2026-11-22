"""OTLP/HTTP receiver for the content-bearing copy of the traces. No authentication.

Bind it to localhost or a private network only: whoever can reach it can read nothing back but can
feed it spans. It answers `POST /v1/traces` (protobuf or JSON, gzip) and `GET /healthz`.
"""

import json
import logging
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse

from ctxflow_edge_worker.config import UsageConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.usage.otlp import DecodeFailure, decode_request, inflate
from ctxflow_edge_worker.usage.service import UsageService

__all__ = ["make_server"]

_log = logging.getLogger("ctxflow_edge_worker.usage.receiver")
_REQUEST_TIMEOUT_S: Final = 30


def make_server(config: UsageConfig, service: UsageService) -> ThreadingHTTPServer:
    """Build the (not yet started) HTTP server for `service`."""

    class Handler(BaseHTTPRequestHandler):
        timeout = _REQUEST_TIMEOUT_S

        def _reply(self, status: int, body: bytes = b"", content_type: str = "text/plain") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            """Health and stats."""
            if self.path != "/healthz":
                self._reply(404)
                return
            body = json.dumps(asdict(service.stats())).encode()
            self._reply(200, body, "application/json")

        def do_POST(self) -> None:
            """Receive an OTLP trace export request."""
            if self.path != "/v1/traces":
                self._reply(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > config.max_body_bytes:
                self._reply(413)
                return
            content_type = self.headers.get("Content-Type", "")
            try:
                body = inflate(
                    self.rfile.read(length), self.headers.get("Content-Encoding"),
                    config.max_body_bytes,
                )  # fmt: skip
                spans = decode_request(body, content_type)
            except DecodeFailure as exc:
                _log.warning("rejected request", extra=log_fields(reason=str(exc)))
                self._reply(400)
                return
            service.ingest(spans)
            if content_type.startswith("application/json"):
                self._reply(200, b"{}", "application/json")
            else:
                self._reply(
                    200, ExportTraceServiceResponse().SerializeToString(), "application/x-protobuf"
                )

        def log_message(self, _format: str, *_args: object) -> None:
            """Silence the default access log (the service logs structured events)."""

    server = ThreadingHTTPServer((config.host, config.port), Handler)
    server.daemon_threads = True
    return server
