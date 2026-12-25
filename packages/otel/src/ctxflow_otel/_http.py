"""HTTP to the ctxflow endpoints, shared by `ctxflow-otel check` and `prompt()`.

The URL, headers and TLS files come from the same variables as the OTLP exporter. A redirect is
never followed: the key must not reach another host.
"""

import base64
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.message import Message
from importlib.metadata import version
from typing import Final, TypeVar
from urllib.parse import unquote

__all__ = [
    "Bounds",
    "Payload",
    "Reply",
    "Tls",
    "error_reason",
    "parse_headers",
    "redact",
    "request",
    "sibling_url",
    "traces_target",
    "within_deadline",
]

TRACES_PATH: Final = "v1/traces"
_DEFAULT_ENDPOINT: Final = "http://localhost:4318/"
# Not Python-urllib: CDNs block it.
_USER_AGENT: Final = f"ctxflow-otel/{version('ctxflow-otel')}"


def parse_headers(raw: str) -> tuple[dict[str, str], list[str]]:
    """`k=v,k2=v2` (URL-encoded, as `OTEL_EXPORTER_OTLP_HEADERS`) as `(headers, problems)`.

    Names are lowercased. An entry without a name or `=`, or a value with a control character,
    is left out and reported in `problems` by its position or name only, never by its value.
    """
    headers: dict[str, str] = {}
    problems: list[str] = []
    for position, entry in enumerate(raw.split(","), 1):
        if not entry.strip():
            continue
        name, sep, value = entry.partition("=")
        name = unquote(name).strip().lower()
        if not sep or not name or not name.isprintable():
            problems.append(f"header entry {position} is not name=value: left out")
            continue
        value = unquote(value).strip()
        if not value.isprintable():
            problems.append(f"header {name!r} has a control character: left out")
            continue
        headers[name] = value
    return headers, problems


def traces_target(env: Mapping[str, str]) -> tuple[str, dict[str, str], list[str]]:
    """The traces URL, headers and header problems of the OTLP/HTTP exporter with `env`.

    `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is used as it is; `OTEL_EXPORTER_OTLP_ENDPOINT` gets
    `/v1/traces` appended; the default is `http://localhost:4318/v1/traces`. Signal headers win over
    the generic ones (see `parse_headers`).
    """
    url = env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if not url:
        base = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip() or _DEFAULT_ENDPOINT
        url = base if base.endswith("/") else base + "/"
        url += TRACES_PATH
    raw = env.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or env.get("OTEL_EXPORTER_OTLP_HEADERS", "")
    headers, problems = parse_headers(raw)
    return url, headers, problems


@dataclass(frozen=True, slots=True)
class Tls:
    """TLS files of a request, as the OTLP exporter reads them: CA bundle, client cert and key."""

    ca_file: str | None = None
    client_cert: str | None = None
    client_key: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Tls":
        """`OTEL_EXPORTER_OTLP_TRACES_*` wins over `OTEL_EXPORTER_OTLP_*` (CERTIFICATE,
        CLIENT_CERTIFICATE, CLIENT_KEY)."""

        def get(name: str) -> str | None:
            value = env.get(f"OTEL_EXPORTER_OTLP_TRACES_{name}") or env.get(
                f"OTEL_EXPORTER_OTLP_{name}"
            )
            return value.strip() or None if value else None

        return cls(get("CERTIFICATE"), get("CLIENT_CERTIFICATE"), get("CLIENT_KEY"))

    def context(self) -> ssl.SSLContext:
        """A verifying client context with these files (system CAs without a CA bundle)."""
        context = ssl.create_default_context(cafile=self.ca_file)
        if self.client_cert:
            context.load_cert_chain(self.client_cert, self.client_key)
        return context


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the headers (the API key) must not reach another host."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        """Refuse every redirect; urllib then raises an `HTTPError` with the 3xx status."""
        return None


def sibling_url(traces_url: str, path: str) -> str | None:
    """The URL of `path` next to a `/v1/traces` URL, or None when the URL does not end in it
    (a custom path: the server's layout is not known)."""
    try:
        parts = urllib.parse.urlsplit(traces_url)
    except ValueError:
        return None
    trimmed = parts.path.rstrip("/")
    if not trimmed.endswith("/" + TRACES_PATH):
        return None
    full = trimmed.removesuffix(TRACES_PATH) + path
    return urllib.parse.urlunsplit(parts._replace(path=full, query="", fragment=""))


def _without_userinfo(url: str) -> str:
    """`url` without `user:password@` (the request URL; credentials go as Basic auth). Only for a
    URL that already parsed."""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def redact(url: str) -> str:
    """`url` for printing: scheme, host, port and path; no `user:password@`, and the query and
    fragment as `?***` / `#***` (they can carry a key)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "<invalid URL>"
    shown = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc.rpartition("@")[2], parts.path, "", "")
    )
    return shown + ("?***" if parts.query else "") + ("#***" if parts.fragment else "")


def error_reason(exc: BaseException) -> str:
    """A fixed description of a request error: never its message, which can hold a header value."""
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        return error_reason(exc.reason)
    known: tuple[tuple[type[BaseException], str], ...] = (
        (TimeoutError, "timed out"),
        (socket.gaierror, "host not found"),
        (ConnectionRefusedError, "connection refused"),
        (ConnectionResetError, "connection reset"),
        (ssl.SSLCertVerificationError, "TLS certificate not trusted"),
        (ssl.SSLError, "TLS error"),
        (FileNotFoundError, "TLS file not found"),
        (urllib.error.URLError, "invalid URL"),
        (UnicodeError, "invalid URL"),
        (ValueError, "invalid URL or header"),
    )
    for kind, text in known:
        if isinstance(exc, kind):
            return text
    errno = getattr(exc, "errno", None)
    return type(exc).__name__ + (f" (errno {errno})" if isinstance(errno, int) else "")


@dataclass(frozen=True, slots=True)
class Reply:
    """What a server answered: the status, the start of the body and the response headers."""

    status: int
    body: bytes
    headers: Message


@dataclass(frozen=True, slots=True)
class Bounds:
    """The limits of a request: seconds per socket operation and bytes of the answer."""

    timeout: float
    limit: int


@dataclass(frozen=True, slots=True)
class Payload:
    """A request body and its content type."""

    body: bytes
    content_type: str


def request(
    url: str, headers: Mapping[str, str], tls: Tls, payload: Payload | None, bounds: Bounds
) -> Reply:
    """One request without redirects, within `bounds`. Raises on network errors. A POST with
    `payload`, or a GET without.

    `user:password@` in the URL becomes Basic auth (as the exporter's HTTP client does), unless the
    headers already carry an `Authorization`.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        user, password = parts.username, parts.password
    except ValueError:
        raise urllib.error.URLError("invalid URL") from None  # never the text: it can hold a key
    sent = dict(headers)
    if payload is not None:
        sent["Content-Type"] = payload.content_type
    if not any(k.lower() == "user-agent" for k in headers):
        sent["User-Agent"] = _USER_AGENT
    if user is not None:
        url = _without_userinfo(url)
        if not any(k.lower() == "authorization" for k in headers):
            pair = f"{unquote(user)}:{unquote(password or '')}"
            sent["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
    prepared = urllib.request.Request(
        url,
        data=None if payload is None else payload.body,
        method="GET" if payload is None else "POST",
        headers=sent,
    )
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if url.lower().startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=tls.context()))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(prepared, timeout=bounds.timeout) as response:
            return Reply(response.status, response.read(bounds.limit), response.headers)
    except urllib.error.HTTPError as exc:
        with exc:
            return Reply(exc.code, exc.read(bounds.limit), exc.headers)


_T = TypeVar("_T")


def within_deadline(
    call: Callable[[], _T], deadline_s: float, thread_name: str
) -> _T | Exception | None:
    """`call()` in a daemon thread: its result, the exception it raised, or None if it did not
    finish within `deadline_s` in total (DNS and a slow server included)."""
    outcome: list[_T | Exception] = []

    def run() -> None:
        try:
            outcome.append(call())
        except Exception as exc:  # returned to the caller, never raised
            outcome.append(exc)

    worker = threading.Thread(target=run, name=thread_name, daemon=True)
    worker.start()
    worker.join(deadline_s)
    return outcome[0] if outcome else None
