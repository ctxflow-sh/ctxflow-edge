"""`ctxflow-otel check`: is this process set up to send to ctxflow?

One line per check (`ok:`, `warn:` or `FAIL:`), exit code 1 if any check failed:

- config: the `CTXFLOW_*` variables parse (`Config.from_env`, the same rules as `init()`).
- exporter: the OTLP/HTTP traces endpoint the SDK exports to (`OTEL_EXPORTER_OTLP_*`), with its
  headers and TLS files. The ctxflow core is recognized and must accept the API key; another
  endpoint (your collector) must accept an empty OTLP request (2xx); other answers are warnings.
- core: with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` (the collector's settings), the core
  must answer and accept that key. Use it where the collector runs: the collector reports healthy
  while its exporter drops every batch with a 401.
- identity: where a check above found the core and the key was accepted, `GET /v1/whoami` says
  which project and environment the key targets and when data last arrived there. A core without
  that endpoint (404), or any other answer, is a warning: the key itself was already checked. When
  the environment is Development or Staging (`environment.kind` of the answer; a core that does not
  send it, or a custom environment, gives no warning) it adds a warning that the key is not for
  production data.

The probe is the request an OTLP exporter sends, to the same URL with the same headers, but with a
`text/plain` body. The core checks the key before the content type: a good key gets `415` with the
core's OTLP error body (nothing is ingested), a bad one `401`. The identity request is a `GET`
that ingests nothing. A redirect is never followed (the key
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
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from importlib.metadata import version
from typing import Final, TypeVar
from urllib.parse import unquote

from ctxflow_otel.config import Config

__all__ = [
    "Level",
    "NoRedirect",
    "Probe",
    "Result",
    "Tls",
    "probe",
    "redact",
    "run_check",
    "traces_target",
]

_TIMEOUT_S: Final = 5.0  # per socket operation
_DEADLINE_S: Final = 10.0  # per probe, in total
_BODY_LIMIT: Final = 4096
_TRACES_PATH: Final = "v1/traces"
_WHOAMI_PATH: Final = "v1/whoami"
_DEFAULT_ENDPOINT: Final = "http://localhost:4318/"
_RPC_INVALID_ARGUMENT: Final = 3  # google.rpc.Code in the core's OTLP error bodies
_REJECTED: Final = frozenset({401, 403})
_REDIRECT: Final = range(300, 400)
_SUCCESS: Final = range(200, 300)
_EMPTY_OTLP: Final = b'{"resourceSpans":[]}'
_HTTP_UNSUPPORTED_MEDIA_TYPE: Final = 415
_HTTP_NOT_FOUND: Final = 404
_ENVIRONMENT_KINDS: Final = frozenset({"development", "staging", "production", "other"})
_NON_PRODUCTION_KINDS: Final = frozenset({"development", "staging"})  # kinds that get a warning
_BMP_MAX: Final = 0xFFFF  # highest code point that `\\uXXXX` can write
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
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


@dataclass(frozen=True, slots=True)
class _Payload:
    """A request body and its content type."""

    body: bytes
    content_type: str


def _request(
    url: str, headers: Mapping[str, str], tls: Tls, payload: _Payload | None
) -> tuple[int, bytes, str]:
    """One request without redirects: `(status, body, Location)`. Raises on network errors.
    A POST with `payload`, or a GET without.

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
    request = urllib.request.Request(
        url,
        data=None if payload is None else payload.body,
        method="GET" if payload is None else "POST",
        headers=sent,
    )
    handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
    if url.lower().startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=tls.context()))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=_TIMEOUT_S) as response:
            return response.status, response.read(_BODY_LIMIT), ""
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read(_BODY_LIMIT), exc.headers.get("Location", "")


_T = TypeVar("_T")


def _within_deadline(call: Callable[[], _T]) -> _T | Exception | None:
    """`call()` in a daemon thread: its result, the exception it raised, or None if it did not
    finish within `_DEADLINE_S` in total (DNS and a slow server included)."""
    outcome: list[_T | Exception] = []

    def run() -> None:
        try:
            outcome.append(call())
        except Exception as exc:  # reported as unreachable, never raised
            outcome.append(exc)

    worker = threading.Thread(target=run, name="ctxflow-check-probe", daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    return outcome[0] if outcome else None


def probe(
    url: str,
    headers: Mapping[str, str],
    tls: Tls | None = None,
    body: bytes = b"{}",
    content_type: str = "text/plain",
) -> Probe:
    """POST `body` to `url` with `headers`, never following a redirect, within `_DEADLINE_S` in
    total (DNS and a slow server included). The default `text/plain` body is never ingested."""
    result = _within_deadline(
        lambda: _request(url, headers, tls or Tls(), _Payload(body, content_type))
    )
    if result is None:
        return Probe(url, None, False, f"no answer within {_DEADLINE_S:.0f} s")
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


def _failure(found: Probe, what: str, shown: str) -> Result | None:
    """The FAIL of an unreachable endpoint, a rejected key or a redirect; None otherwise."""
    if found.status is None:
        return Result(Level.FAIL, f"{what} unreachable at {shown}: {found.error}")
    if found.status in _REJECTED:
        return Result(Level.FAIL, f"{what} rejected the key ({found.status}) at {shown}")
    if found.status in _REDIRECT:
        return Result(Level.FAIL, f"{what} at {shown}: {_redirect(found)}")
    return None


def _whoami_url(traces_url: str) -> str | None:
    """The `/v1/whoami` URL next to a `/v1/traces` URL, or None when the URL does not end in it
    (a custom path: the core's layout is not known)."""
    try:
        parts = urllib.parse.urlsplit(traces_url)
    except ValueError:
        return None
    suffix = "/" + _TRACES_PATH
    trimmed = parts.path.rstrip("/")
    if not trimmed.endswith(suffix):
        return None
    path = trimmed.removesuffix(_TRACES_PATH) + _WHOAMI_PATH
    return urllib.parse.urlunsplit(parts._replace(path=path, query="", fragment=""))


def _shown(value: str) -> str:
    """`value` for the terminal: a character that is not printable (control, zero-width joiner...)
    as `\\uXXXX`, so a name from the core cannot move the cursor or hide text."""
    return "".join(
        c if c.isprintable() else f"\\u{ord(c):04x}" if ord(c) <= _BMP_MAX else f"\\U{ord(c):08x}"
        for c in value
    )


def _ago(moment: str, now: datetime) -> str | None:
    """`3 min ago` for an ISO 8601 `moment`, or None if it does not parse. Under a minute (or in
    the future, clock skew) is `just now`."""
    try:
        then = datetime.fromisoformat(moment)
    except ValueError:
        return None
    if then.tzinfo is None:
        return None
    seconds = int((now - then).total_seconds())
    for unit, size in (("day", 86400), ("hour", 3600), ("min", 60)):
        if seconds >= size:
            count = seconds // size
            plural = "s" if unit != "min" and count != 1 else ""
            return f"{count} {unit}{plural} ago"
    return "just now"


def _whoami_body(url: str, headers: Mapping[str, str], tls: Tls | None) -> bytes | Result:
    """The body of a successful `GET` of `url`, or the warning that says why there is none."""
    shown = redact(url)
    got = _within_deadline(lambda: _request(url, headers, tls or Tls(), None))
    if got is None:
        return Result(Level.WARN, f"identity: no answer within {_DEADLINE_S:.0f} s at {shown}")
    if isinstance(got, Exception):
        return Result(Level.WARN, f"identity: unreachable at {shown}: {_reason(got)}")
    status, body, location = got
    if status == _HTTP_NOT_FOUND:
        return Result(
            Level.WARN,
            f"identity: {shown} not found: this core is older, project and environment not shown",
        )
    if status in _REDIRECT:
        redirect = _redirect(Probe(url, status, False, location=location))
        return Result(Level.WARN, f"identity: {redirect}")
    if status not in _SUCCESS:
        return Result(Level.WARN, f"identity: {shown} answered HTTP {status}")
    return body


def _identity(url: str | None, headers: Mapping[str, str], tls: Tls | None = None) -> list[Result]:
    """Ask the core which project and environment the key targets (`GET /v1/whoami`).

    Never a FAIL: the key was already accepted by the probe before, so an older core (404) or any
    other answer only means the line cannot be shown. A key of a Development or Staging
    environment adds a second line (a warning).
    """
    if url is None:
        return [Result(Level.WARN, "identity: the endpoint is not .../v1/traces, not asked")]
    body = _whoami_body(url, headers, tls)
    if isinstance(body, Result):
        return [body]
    try:
        parsed: object = json.loads(body)
    except ValueError:
        parsed = None
    shape = _whoami_fields(parsed)
    if shape is None:
        return [
            Result(Level.WARN, f"identity: {redact(url)} sent an answer that is not the core's")
        ]
    project, environment, last, kind = shape
    project, environment = _shown(project), _shown(environment)
    when = "no events yet"
    if last is not None:
        ago = _ago(last, datetime.now(UTC))
        when = f"last event {ago}" if ago else f"last event at {_shown(last)}"
    results = [
        Result(
            Level.OK,
            f'identity: key targets project "{project}", environment "{environment}", {when}',
        )
    ]
    if kind in _NON_PRODUCTION_KINDS:
        results.append(
            Result(
                Level.WARN,
                f'identity: key targets environment "{environment}" ({kind}), not production: '
                "data sent with this key shows only there. For production data, create a key in "
                "the project's Production environment.",
            )
        )
    return results


def _whoami_fields(parsed: object) -> tuple[str, str, str | None, str | None] | None:
    """`(project, environment, lastEventAt, kind)` of a `/v1/whoami` body (the core's whoami
    answer), or None if it does not have that shape. `kind` is None when the core does not send
    `environment.kind` (older core), or sends something that is not one of its four values."""
    if not isinstance(parsed, dict):
        return None
    project, environment = parsed.get("project"), parsed.get("environment")
    if not isinstance(project, dict) or not isinstance(environment, dict):
        return None
    project_name, environment_name = project.get("name"), environment.get("name")
    last = parsed.get("lastEventAt")
    if not isinstance(project_name, str) or not isinstance(environment_name, str):
        return None
    if not (last is None or isinstance(last, str)):
        return None
    kind = environment.get("kind")
    known = kind if isinstance(kind, str) and kind in _ENVIRONMENT_KINDS else None
    return project_name, environment_name, last, known


def _exporter(env: Mapping[str, str], url: str, headers: Mapping[str, str]) -> list[Result]:
    exporter = env.get("OTEL_TRACES_EXPORTER", "").strip().lower() or "otlp_proto_http"
    if exporter != "otlp_proto_http":
        return [Result(Level.WARN, f"OTEL_TRACES_EXPORTER={exporter}: the endpoint is not probed")]
    shown, tls = redact(url), Tls.from_env(env)
    found = probe(url, headers, tls)
    if found.is_core:
        accepted = Result(Level.OK, f"exporter sends to the ctxflow core at {shown}, key accepted")
        return [accepted, *_identity(_whoami_url(url), headers, tls)]
    if found.status == _HTTP_UNSUPPORTED_MEDIA_TYPE:
        # Not the core: an OTLP receiver (your collector) accepts an empty request, which
        # forwards nothing.
        found = probe(url, headers, tls, _EMPTY_OTLP, "application/json")
    failed = _failure(found, "exporter endpoint", shown)
    if failed is not None:
        return [failed]
    if found.status in _SUCCESS:
        return [
            Result(
                Level.OK,
                f"exporter endpoint at {shown} accepts OTLP (HTTP {found.status}, not the "
                "ctxflow core: your collector, which holds the API key)",
            )
        ]
    return [Result(Level.WARN, f"exporter endpoint at {shown} answered HTTP {found.status}")]


def _core(endpoint: str, api_key: str) -> list[Result]:
    try:
        parts = urllib.parse.urlsplit(endpoint)
        url = urllib.parse.urlunsplit(
            parts._replace(path=parts.path.rstrip("/") + "/" + _TRACES_PATH)
        )
    except ValueError:
        return [Result(Level.FAIL, "CTXFLOW_CORE_ENDPOINT: invalid URL")]
    shown = redact(url)
    found = probe(url, {"Authorization": f"Bearer {api_key}"})
    failed = _failure(found, "CTXFLOW_CORE_ENDPOINT", shown)
    if failed is not None:
        return [failed]
    if found.is_core:
        accepted = Result(Level.OK, f"core accepts CTXFLOW_API_KEY at {shown}")
        return [accepted, *_identity(_whoami_url(url), {"Authorization": f"Bearer {api_key}"})]
    # 200 is no proof either: the core never answers 200 to this probe, so something else does.
    return [
        Result(
            Level.FAIL,
            f"unexpected answer {found.status} at {shown}: CTXFLOW_CORE_ENDPOINT may not be the "
            "ctxflow core (a proxy or another service)",
        )
    ]


def run_check(env: Mapping[str, str] | None = None) -> int:
    """Run every check, print one line each, return 0 if none failed, else 1."""
    source = os.environ if env is None else env
    results: list[Result] = []
    url, headers, problems = traces_target(source)
    results.extend(Result(Level.FAIL, f"exporter headers: {p}") for p in problems)
    try:
        Config.from_env(source)
    except ValueError as exc:
        results.append(Result(Level.FAIL, f"config: {exc}"))
    else:
        results.append(Result(Level.OK, "config: ok"))
    results.extend(_exporter(source, url, headers))
    endpoint = source.get("CTXFLOW_CORE_ENDPOINT", "").strip()
    api_key = source.get("CTXFLOW_API_KEY", "").strip()
    if endpoint and api_key and not api_key.isprintable():
        results.append(Result(Level.FAIL, "CTXFLOW_API_KEY has a control character"))
    elif endpoint and api_key:
        results.extend(_core(endpoint, api_key))
    elif endpoint or api_key:
        results.append(
            Result(Level.FAIL, "set both CTXFLOW_CORE_ENDPOINT and CTXFLOW_API_KEY, or neither")
        )
    for result in results:
        print(f"{result.level.value}: {result.message}")
    return 1 if any(r.level is Level.FAIL for r in results) else 0
