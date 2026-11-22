"""OTLP/HTTP receiver for the content-bearing copy of the traces. No authentication.

Bind it to localhost or a private network only: whoever can reach it can read nothing back but can
feed it spans. It answers `POST /v1/traces` (protobuf or JSON, gzip) and `GET /healthz`.
Bodies need a `Content-Length` (chunked uploads get 411); at most `MAX_CONCURRENT` posts are
handled at once (more get 503) and each request has a total time limit.
"""

import json
import logging
import sys
import threading
import time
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
_SOCKET_TIMEOUT_S: Final = 10
_REQUEST_DEADLINE_S: Final = 30
_MAX_CONCURRENT: Final = 8
_SWEEPER_STALE_S: Final = 10
_CHUNK: Final = 64 * 1024


class _Server(ThreadingHTTPServer):
    """Threaded server with a longer accept queue; handler threads are joined on close."""

    request_queue_size = 128
    daemon_threads = False

    def __init__(self, config: UsageConfig, service: UsageService) -> None:
        """Bind to `config.host:config.port`; requests are handled by `_Handler`."""
        self.config = config
        self.service = service
        self.slots = threading.BoundedSemaphore(_MAX_CONCURRENT)
        super().__init__((config.host, config.port), _Handler)

    def handle_error(self, request: object, _client_address: object) -> None:
        """Log only the exception type: a traceback could quote request content."""
        exc = sys.exc_info()[1]
        _log.error("request failed", extra=log_fields(error=type(exc).__name__))


def _read_body(handler: BaseHTTPRequestHandler, length: int, deadline: float) -> bytes | None:
    """Read exactly `length` bytes; None if the total deadline passes or the client stalls.

    Each read takes what is available (`read1`) under a socket timeout of the time left, so a
    client that trickles bytes cannot outlast the deadline.
    """
    parts: list[bytes] = []
    remaining = length
    while remaining > 0:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        handler.connection.settimeout(min(left, _SOCKET_TIMEOUT_S))
        try:
            chunk = handler.rfile.read1(min(_CHUNK, remaining))
        except TimeoutError:
            return None
        if not chunk:
            return None
        parts.append(chunk)
        remaining -= len(chunk)
    return b"".join(parts)


class _Handler(BaseHTTPRequestHandler):
    timeout = _SOCKET_TIMEOUT_S

    @property
    def _srv(self) -> _Server:
        if not isinstance(self.server, _Server):
            raise TypeError("handler used outside the usage receiver")
        return self.server

    def _reply(self, status: int, body: bytes = b"", content_type: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if status in (400, 408, 411, 413, 503):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Health and stats; 503 if the sweeper stopped."""
        if self.path != "/healthz":
            self._reply(404)
            return
        stats = self._srv.service.stats()
        ok = stats.sweeper_age_s < _SWEEPER_STALE_S
        body = json.dumps({"sweeper_ok": ok, **asdict(stats)}).encode()
        self._reply(200 if ok else 503, body, "application/json")

    def _length(self) -> int | None:
        """Validated Content-Length, or None after replying with the error."""
        raw = self.headers.get("Content-Length")
        status = 0
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower() or raw is None:
            status = 411
        elif not raw.isascii() or not raw.isdigit():
            status = 400
        elif int(raw) > self._srv.config.max_body_bytes:
            status = 413
        if status:
            self._reply(status)
            return None
        return int(raw or 0)

    def do_POST(self) -> None:
        """Receive an OTLP trace export request."""
        if self.path != "/v1/traces":
            self._reply(404)
            return
        slots = self._srv.slots
        if not slots.acquire(blocking=False):
            self._reply(503)
            return
        try:
            self._receive()
        finally:
            slots.release()

    def _receive(self) -> None:
        length = self._length()
        if length is None:
            return
        raw = _read_body(self, length, time.monotonic() + _REQUEST_DEADLINE_S)
        if raw is None:
            self._reply(408)
            return
        content_type = self.headers.get("Content-Type", "")
        try:
            body = inflate(
                raw, self.headers.get("Content-Encoding"), self._srv.config.max_body_bytes
            )
            spans = decode_request(body, content_type)
        except DecodeFailure as exc:
            _log.warning("rejected request", extra=log_fields(reason=str(exc)))
            self._reply(400)
            return
        self._srv.service.ingest(spans)
        if content_type.startswith("application/json"):
            self._reply(200, b"{}", "application/json")
        else:
            self._reply(
                200, ExportTraceServiceResponse().SerializeToString(), "application/x-protobuf"
            )

    def log_message(self, _format: str, *_args: object) -> None:
        """Silence the default access log (the service logs structured events)."""


def make_server(config: UsageConfig, service: UsageService) -> ThreadingHTTPServer:
    """Build the (not yet started) HTTP server for `service`."""
    return _Server(config, service)
