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

import json
import os
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

from ctxflow_otel._http import (
    TRACES_PATH,
    Bounds,
    Payload,
    Reply,
    Tls,
    error_reason,
    parse_headers,
    redact,
    request,
    sibling_url,
    traces_target,
    within_deadline,
)
from ctxflow_otel.config import Config

__all__ = [
    "Level",
    "Probe",
    "Result",
    "Tls",
    "parse_headers",
    "probe",
    "redact",
    "run_check",
    "traces_target",
]

_TIMEOUT_S: Final = 5.0  # per socket operation
_DEADLINE_S: Final = 10.0  # per probe, in total
_BODY_LIMIT: Final = 4096
_BOUNDS: Final = Bounds(_TIMEOUT_S, _BODY_LIMIT)
_WHOAMI_PATH: Final = "v1/whoami"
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


def _probed(
    url: str, headers: Mapping[str, str], tls: Tls, payload: Payload | None
) -> Reply | Exception | None:
    """One request of the check, within `_DEADLINE_S` in total."""
    return within_deadline(
        lambda: request(url, headers, tls, payload, _BOUNDS),
        _DEADLINE_S,
        "ctxflow-check-probe",
    )


def probe(
    url: str,
    headers: Mapping[str, str],
    tls: Tls | None = None,
    body: bytes = b"{}",
    content_type: str = "text/plain",
) -> Probe:
    """POST `body` to `url` with `headers`, never following a redirect, within `_DEADLINE_S` in
    total (DNS and a slow server included). The default `text/plain` body is never ingested."""
    result = _probed(url, headers, tls or Tls(), Payload(body, content_type))
    if result is None:
        return Probe(url, None, False, f"no answer within {_DEADLINE_S:.0f} s")
    if isinstance(result, Exception):
        return Probe(url, None, False, error_reason(result))
    is_core = result.status == _HTTP_UNSUPPORTED_MEDIA_TYPE and _is_core_body(result.body)
    return Probe(url, result.status, is_core, location=result.headers.get("Location", ""))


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
    got = _probed(url, headers, tls or Tls(), None)
    if got is None:
        return Result(Level.WARN, f"identity: no answer within {_DEADLINE_S:.0f} s at {shown}")
    if isinstance(got, Exception):
        return Result(Level.WARN, f"identity: unreachable at {shown}: {error_reason(got)}")
    status, body = got.status, got.body
    if status == _HTTP_NOT_FOUND:
        return Result(
            Level.WARN,
            f"identity: {shown} not found: this core is older, project and environment not shown",
        )
    if status in _REDIRECT:
        redirect = _redirect(Probe(url, status, False, location=got.headers.get("Location", "")))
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
        return [accepted, *_identity(sibling_url(url, _WHOAMI_PATH), headers, tls)]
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
            parts._replace(path=parts.path.rstrip("/") + "/" + TRACES_PATH)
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
        return [
            accepted,
            *_identity(sibling_url(url, _WHOAMI_PATH), {"Authorization": f"Bearer {api_key}"}),
        ]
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
