"""The HTTP server of the stub: `/<provider>/...` goes to the provider module of that name."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import TracebackType
from typing import Self

from ctxflow_e2e.jsonutil import JsonObject, JsonValue, obj, parse
from ctxflow_e2e.stub.http import Provider, Reply, Request
from ctxflow_e2e.stub.openai import OpenAI

PROVIDERS: dict[str, Provider] = {"openai": OpenAI()}


class StubServer:
    """Serves the canned answers of one scenario on an ephemeral local port.

    `script` maps a provider name to its answers, e.g. `{"openai": {"<model>": {...}}}`.
    """

    def __init__(self, script: JsonObject) -> None:
        """Bind a free port on the loopback interface."""
        self.script = script
        self.requests: list[str] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            """One HTTP exchange."""

            def do_GET(self) -> None:
                """Answer a GET."""
                self._serve()

            def do_POST(self) -> None:
                """Answer a POST."""
                self._serve()

            def log_message(self, format: str, *args: object) -> None:
                """Stay silent."""

            def _serve(self) -> None:
                """Route to the provider and write its reply."""
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                reply = stub.route(self.command, self.path.split("?")[0], raw)
                self.send_response(reply.status)
                self.send_header("Connection", "close")
                if reply.events is None:
                    payload = json.dumps(reply.body).encode()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for name, data in reply.events:
                    head = f"event: {name}\n" if name else ""
                    self.wfile.write(f"{head}data: {data}\n\n".encode())
                    self.wfile.flush()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        """The bound port."""
        return int(self._server.server_address[1])

    def base_url(self, provider: str) -> str:
        """The base URL of one provider, e.g. `http://127.0.0.1:1234/openai/v1`."""
        return f"http://127.0.0.1:{self.port}/{provider}/v1"

    def route(self, method: str, path: str, raw: bytes) -> Reply:
        """The reply to one request; an unknown provider or route is a 404."""
        self.requests.append(f"{method} {path}")
        _, _, rest = path.partition("/")
        name, _, tail = rest.partition("/")
        provider = PROVIDERS.get(name)
        if provider is None:
            return Reply(404, {"error": {"message": f"no stub for {name!r}", "type": "not_found"}})
        try:
            body = obj(parse(raw)) if raw else {}
            answers: JsonValue = self.script.get(name)
            request = Request(method, "/" + tail.removeprefix("v1/"), body)
            return provider.handle(request, obj(answers, f"script.{name}") if answers else {})
        except Exception as exc:  # a stub bug must reach the app as a JSON error, not a reset
            message = f"stub error: {type(exc).__name__}: {exc}"
            return Reply(500, {"error": {"message": message, "type": "stub_error"}})

    def __enter__(self) -> Self:
        """Start serving."""
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Stop serving."""
        self._server.shutdown()
        self._server.server_close()
