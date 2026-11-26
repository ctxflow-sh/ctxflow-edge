"""`ctxflow-otel check`: is this process set up to send to ctxflow?

One line per check (`ok:`, `warn:` or `FAIL:`), exit code 1 if any check failed:

- config: the `CTXFLOW_*` variables parse (`Config.from_env`, the same rules as `init()`).
- custody and key: `on` and `collector` need `CTXFLOW_HMAC_KEY` (ADR-014); the key id is printed so
  you can compare it between ingestion, agent and collector hosts; `collector` while the exporter
  sends to ctxflow itself is reported (the SDK then applies `on`).
- exporter: the OTLP/HTTP traces endpoint the SDK exports to (`OTEL_EXPORTER_OTLP_*`), with its
  headers and TLS files. The ctxflow core is recognized and must accept the API key; another
  endpoint (your collector) must accept an empty OTLP request (2xx); other answers are warnings.
- core: with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` (the collector's settings), the core
  must answer and accept that key. Use it where the collector runs: the collector reports healthy
  while its exporter drops every batch with a 401.

The probe is the request an OTLP exporter sends, to the same URL with the same headers, but with a
`text/plain` body. The core checks the key before the content type: a good key gets `415` with the
core's OTLP error body (nothing is ingested), a bad one `401`. A redirect is never followed (the key
must not reach another host) and fails the check; each probe has a 10 s deadline in total.
"""

import base64
import json
import os
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib.metadata import version
from typing import Final
from urllib.parse import unquote

from ctxflow_semconv import CustodyMode

from ctxflow_otel.config import Config
from ctxflow_otel.guard import targets_ctxflow
from ctxflow_otel.text import key_id

__all__ = ["Level", "Probe", "Result", "Tls", "probe", "redact", "run_check", "traces_target"]

_TIMEOUT_S: Final = 5.0  # per socket operation
_DEADLINE_S: Final = 10.0  # per probe, in total
_BODY_LIMIT: Final = 4096
_TRACES_PATH: Final = "v1/traces"
_DEFAULT_ENDPOINT: Final = "http://localhost:4318/"
_RPC_INVALID_ARGUMENT: Final = 3  # google.rpc.Code in the core's OTLP error bodies
_REJECTED: Final = frozenset({401, 403})
_REDIRECT: Final = range(300, 400)
_SUCCESS: Final = range(200, 300)
_EMPTY_OTLP: Final = b'{"resourceSpans":[]}'
_HTTP_UNSUPPORTED_MEDIA_TYPE: Final = 415
_MIN_KEY_BYTES: Final = 32
_USER_AGENT: Final = f"ctxflow-otel/{version('ctxflow-otel')}"  # not Python-urllib: CDNs block it


class Level(StrEnum):
    """Outcome of one check."""

    OK = "ok"
    WARN = "warn"
    FAIL = "FAIL"


@dataclass(frozen=True, slots=True)
class Result:
    """One check: its level and one line that says what is wrong (or that it is fine)."""

    level: Level
    message: str


@dataclass(frozen=True, slots=True)
class Probe:
    """What an OTLP/HTTP endpoint answered to the probe: `status` is None if it is unreachable."""

    url: str
    status: int | None
    is_core: bool
    error: str = ""
    location: str = ""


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
        url += _TRACES_PATH
    raw = env.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or env.get("OTEL_EXPORTER_OTLP_HEADERS", "")
    headers, problems = parse_headers(raw)
    return url, headers, problems


@dataclass(frozen=True, slots=True)
class Tls:
    """TLS files of the probe, as the OTLP exporter reads them: CA bundle, client cert and key."""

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


def _reason(exc: BaseException) -> str:
    """A fixed description of a probe error: never its message, which can hold a header value."""
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        return _reason(exc.reason)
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


def _request(
    url: str, headers: Mapping[str, str], body: bytes, content_type: str, tls: Tls
) -> tuple[int, bytes, str]:
    """One POST without redirects: `(status, body, Location)`. Raises on network errors.

    `user:password@` in the URL becomes Basic auth (as the exporter's HTTP client does), unless the
    headers already carry an `Authorization`.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        user, password = parts.username, parts.password
    except ValueError:
        raise urllib.error.URLError("invalid URL") from None  # never the text: it can hold a key
    sent = {**headers, "Content-Type": content_type}
    if not any(k.lower() == "user-agent" for k in headers):
        sent["User-Agent"] = _USER_AGENT
    if user is not None:
        url = _without_userinfo(url)
        if not any(k.lower() == "authorization" for k in headers):
            pair = f"{unquote(user)}:{unquote(password or '')}"
            sent["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
    request = urllib.request.Request(url, data=body, method="POST", headers=sent)
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if url.lower().startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=tls.context()))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=_TIMEOUT_S) as response:
            return response.status, response.read(_BODY_LIMIT), ""
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read(_BODY_LIMIT), exc.headers.get("Location", "")


def probe(
    url: str,
    headers: Mapping[str, str],
    tls: Tls | None = None,
    body: bytes = b"{}",
    content_type: str = "text/plain",
) -> Probe:
    """POST `body` to `url` with `headers`, never following a redirect, within `_DEADLINE_S` in
    total (DNS and a slow server included). The default `text/plain` body is never ingested."""
    outcome: list[tuple[int, bytes, str] | Exception] = []

    def run() -> None:
        try:
            outcome.append(_request(url, headers, body, content_type, tls or Tls()))
        except Exception as exc:  # reported as unreachable, never raised
            outcome.append(exc)

    worker = threading.Thread(target=run, name="ctxflow-check-probe", daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    if not outcome:
        return Probe(url, None, False, f"no answer within {_DEADLINE_S:.0f} s")
    result = outcome[0]
    if isinstance(result, Exception):
        return Probe(url, None, False, _reason(result))
    status, answer, location = result
    is_core = status == _HTTP_UNSUPPORTED_MEDIA_TYPE and _is_core_body(answer)
    return Probe(url, status, is_core, location=location)


def _redirect(found: Probe) -> str:
    """The redirect, naming only the target host (never the `Location` text)."""
    try:
        host = urllib.parse.urlsplit(urllib.parse.urljoin(found.url, found.location)).hostname
    except ValueError:
        host = None
    return f"redirect ({found.status}) to {host or 'an invalid or unknown host'} not followed"


def _is_core_body(body: bytes) -> bool:
    """True for the core's error body for an unsupported content type: `{"code":3,...}`."""
    try:
        parsed: object = json.loads(body)
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("code") == _RPC_INVALID_ARGUMENT


def _custody(config: Config, url: str, headers: Mapping[str, str]) -> list[Result]:
    mode = config.custody
    results: list[Result] = []
    if config.hmac_key:
        kid = key_id(config.hmac_key.encode("utf-8"))
        results.append(
            Result(
                Level.OK,
                f"CTXFLOW_HMAC_KEY set, key id {kid}: it must be the same on every ingestion, "
                "agent and collector host",
            )
        )
        if len(config.hmac_key.encode("utf-8")) < _MIN_KEY_BYTES:
            results.append(
                Result(
                    Level.WARN, "CTXFLOW_HMAC_KEY is shorter than 32 bytes: openssl rand -hex 32"
                )
            )
    elif mode is CustodyMode.OFF:
        results.append(
            Result(Level.OK, "custody off without a key: ids as stored, plain sha256 hashes")
        )
    else:
        results.append(
            Result(
                Level.FAIL,
                f"CTXFLOW_CUSTODY={mode.value} needs CTXFLOW_HMAC_KEY: without it no chunk ids, "
                "hashes or usage per chunk leave the SDK",
            )
        )
    if mode is CustodyMode.COLLECTOR and targets_ctxflow(url, " ".join(headers.values())):
        results.append(
            Result(
                Level.WARN,
                f"CTXFLOW_CUSTODY=collector but the exporter sends to ctxflow itself "
                f"({redact(url)}): "
                "the SDK applies `on`. Point it at your ctxflow collector",
            )
        )
    return results


def _failure(found: Probe, what: str, shown: str) -> Result | None:
    """The FAIL of an unreachable endpoint, a rejected key or a redirect; None otherwise."""
    if found.status is None:
        return Result(Level.FAIL, f"{what} unreachable at {shown}: {found.error}")
    if found.status in _REJECTED:
        return Result(Level.FAIL, f"{what} rejected the key ({found.status}) at {shown}")
    if found.status in _REDIRECT:
        return Result(Level.FAIL, f"{what} at {shown}: {_redirect(found)}")
    return None


def _exporter(env: Mapping[str, str], url: str, headers: Mapping[str, str]) -> Result:
    exporter = env.get("OTEL_TRACES_EXPORTER", "").strip().lower() or "otlp_proto_http"
    if exporter != "otlp_proto_http":
        return Result(Level.WARN, f"OTEL_TRACES_EXPORTER={exporter}: the endpoint is not probed")
    shown, tls = redact(url), Tls.from_env(env)
    found = probe(url, headers, tls)
    if found.is_core:
        return Result(Level.OK, f"exporter sends to the ctxflow core at {shown}, key accepted")
    if found.status == _HTTP_UNSUPPORTED_MEDIA_TYPE:
        # Not the core: an OTLP receiver (your collector) accepts an empty request, which
        # forwards nothing.
        found = probe(url, headers, tls, _EMPTY_OTLP, "application/json")
    failed = _failure(found, "exporter endpoint", shown)
    if failed is not None:
        return failed
    if found.status in _SUCCESS:
        return Result(
            Level.OK,
            f"exporter endpoint at {shown} accepts OTLP (HTTP {found.status}, not the ctxflow "
            "core: your collector, which holds the API key)",
        )
    return Result(Level.WARN, f"exporter endpoint at {shown} answered HTTP {found.status}")


def _core(endpoint: str, api_key: str) -> Result:
    try:
        parts = urllib.parse.urlsplit(endpoint)
        url = urllib.parse.urlunsplit(
            parts._replace(path=parts.path.rstrip("/") + "/" + _TRACES_PATH)
        )
    except ValueError:
        return Result(Level.FAIL, "CTXFLOW_CORE_ENDPOINT: invalid URL")
    shown = redact(url)
    found = probe(url, {"Authorization": f"Bearer {api_key}"})
    failed = _failure(found, "CTXFLOW_CORE_ENDPOINT", shown)
    if failed is not None:
        return failed
    if found.is_core:
        return Result(Level.OK, f"core accepts CTXFLOW_API_KEY at {shown}")
    # 200 is no proof either: the core never answers 200 to this probe, so something else does.
    return Result(
        Level.FAIL,
        f"unexpected answer {found.status} at {shown}: CTXFLOW_CORE_ENDPOINT may not be the "
        "ctxflow core (a proxy or another service)",
    )


def run_check(env: Mapping[str, str] | None = None) -> int:
    """Run every check, print one line each, return 0 if none failed, else 1."""
    source = os.environ if env is None else env
    results: list[Result] = []
    url, headers, problems = traces_target(source)
    results.extend(Result(Level.FAIL, f"exporter headers: {p}") for p in problems)
    try:
        config = Config.from_env(source)
    except ValueError as exc:
        results.append(Result(Level.FAIL, f"config: {exc}"))
    else:
        usage = "on" if config.usage else "off"
        results.append(
            Result(Level.OK, f"config: CTXFLOW_CUSTODY={config.custody.value}, usage {usage}")
        )
        results.extend(_custody(config, url, headers))
    results.append(_exporter(source, url, headers))
    endpoint = source.get("CTXFLOW_CORE_ENDPOINT", "").strip()
    api_key = source.get("CTXFLOW_API_KEY", "").strip()
    if endpoint and api_key and not api_key.isprintable():
        results.append(Result(Level.FAIL, "CTXFLOW_API_KEY has a control character"))
    elif endpoint and api_key:
        results.append(_core(endpoint, api_key))
    elif endpoint or api_key:
        results.append(
            Result(Level.FAIL, "set both CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY, or neither")
        )
    for result in results:
        print(f"{result.level.value}: {result.message}")
    return 1 if any(r.level is Level.FAIL for r in results) else 0
