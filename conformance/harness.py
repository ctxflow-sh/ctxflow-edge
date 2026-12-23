"""SDK conformance harness: an OTLP/HTTP stub, the normalization and the driver runner (tier 2).

The stub also captures the scores a driver sends to `/v1/scores`, and answers them with the
faults the scenario programs (`scoreFaults`, by score name). It counts the attempts of each score
and the warnings the driver reports for it (`sdk-spec.md`, section 7).

A driver plays one scenario (`conformance/scenarios/<name>.json`) and exports it to the stub; the
stub normalizes what it received. `docs/sdk-spec.md`, section 7, is the specification.

Usage:
    python conformance/harness.py run <scenario> [--driver python] [--out FILE]
    python conformance/harness.py gen [--check]    regenerate (or check) the goldens
    python conformance/harness.py compare <driver> [scenario ...]    diff a driver against them

`run` prints (or writes) the normalized JSON. `gen` plays every scenario with the reference
(Python) driver and writes `<name>.golden.json` next to it; with `--check` it fails if a committed
golden differs.

A scenario with a `drivers` field is played only by those drivers (it uses a library of one
language). The Python driver does not play it, so `gen` writes no golden for it: its golden is
fixed by hand, and the other drivers skip it.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import gzip
import json
import os
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BufferedIOBase
from pathlib import Path
from typing import Any, Final

from google.protobuf.json_format import MessageToDict
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

ROOT: Final = Path(__file__).resolve().parents[1]
SCENARIOS: Final = ROOT / "conformance" / "scenarios"
DRIVERS: Final = ROOT / "conformance" / "drivers"
REFERENCE_DRIVER: Final = "python"
DRIVER_TIMEOUT_S: Final = 60

# What an SDK other than Python does not produce (sdk-spec section 1): the read-side item identity
# of retrieval spans. Every SDK writes it on the spans of its `selection` helper, so it stays there.
PYTHON_ONLY_ATTRIBUTES: Final = frozenset(
    {
        "ctxflow.retrieval.item_ids",
        "ctxflow.retrieval.item_hashes",
        "ctxflow.retrieval.item_verifiable",
    }
)
PROFILES: Final = ("full", "common")
DISTRO_PLACEHOLDER: Final = "<distro>"
# Instrumentation scope of the spans an SDK makes itself (`step`). Each language names it its own
# way (`scope` in `driver.json`); the goldens write this one.
SDK_SCOPE: Final = "ctxflow/otel"

Json = dict[str, Any]


def _read_chunked(stream: BufferedIOBase) -> bytes:
    """The body of a chunked request (chunk extensions and trailers are ignored)."""
    body = bytearray()
    while True:
        size = int(stream.readline().split(b";")[0].strip() or b"0", 16)
        if size == 0:
            while stream.readline().strip():  # trailers, up to the empty line
                pass
            return bytes(body)
        body += stream.read(size)
        stream.readline()  # the CRLF after the chunk


@dataclass(frozen=True)
class ScoreRequest:
    """One `POST /v1/scores` as the stub received it, and the status it answered."""

    authorization: str | None
    content_type: str | None
    body: Json
    status: int | None  # None: the connection was closed without an answer


def _score_answer(body: Json, faults: Json) -> Json:
    """The programmed answer of the first score of `body` that has one, else all accepted."""
    for entry in body["scores"]:
        if entry["field"] in faults:
            fault: Json = faults[entry["field"]]
            return fault
    return {"status": 200, "body": {"accepted": len(body["scores"]), "errors": []}}


class OtlpStub:
    """An OTLP/HTTP receiver on a free local port; keeps every `ExportTraceServiceRequest`.

    It also keeps every score request. `POST /_stub/refuse` (`{"ms": n}`) makes the port refuse
    connections for that long, and is answered once it does.
    """

    def __init__(self, score_faults: Json | None = None) -> None:
        """Bind a free port on 127.0.0.1 (not started yet)."""
        self.requests: list[ExportTraceServiceRequest] = []
        self.scores: list[ScoreRequest] = []
        lock = threading.Lock()
        requests, scores, faults = self.requests, self.scores, score_faults or {}
        refuse = self._refuse

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                    body = _read_chunked(self.rfile)
                elif "Content-Length" in self.headers:
                    body = self.rfile.read(int(self.headers["Content-Length"]))
                else:
                    self.send_error(411)
                    return
                encoding = self.headers.get("Content-Encoding", "identity")
                if encoding == "gzip":
                    body = gzip.decompress(body)
                elif encoding == "deflate":
                    body = zlib.decompress(body)
                elif encoding != "identity":
                    self.send_error(415, "unsupported Content-Encoding")
                    return
                if self.path == "/_stub/refuse":
                    refuse(json.loads(body)["ms"] / 1000)
                    self._answer(200, {})
                    return
                if self.path == "/v1/scores":
                    received = json.loads(body)
                    answer = _score_answer(received, faults)
                    with lock:
                        scores.append(
                            ScoreRequest(
                                self.headers.get("Authorization"),
                                self.headers.get("Content-Type"),
                                received,
                                answer.get("status"),
                            )
                        )
                    if answer.get("drop"):
                        self.close_connection = True
                        return
                    self._answer(answer["status"], answer["body"], answer.get("headers"))
                    return
                if self.path != "/v1/traces" or "protobuf" not in self.headers.get(
                    "Content-Type", ""
                ):
                    self.send_error(404 if self.path != "/v1/traces" else 415)
                    return
                with lock:
                    requests.append(ExportTraceServiceRequest.FromString(body))
                payload = ExportTraceServiceResponse().SerializeToString()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _answer(
                self, status: int, body: Json, headers: dict[str, str] | None = None
            ) -> None:
                payload = json.dumps(body).encode()
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                """Keep the output quiet."""

        self._handler = Handler
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._restart: threading.Thread | None = None

    def _refuse(self, seconds: float) -> None:
        """Close the listening socket for `seconds`; return once it is closed."""
        closed = threading.Event()

        def restart() -> None:
            self._server.shutdown()
            self._server.server_close()
            closed.set()
            time.sleep(seconds)
            self._server = ThreadingHTTPServer(("127.0.0.1", self._port), self._handler)
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()

        self._restart = threading.Thread(target=restart)
        self._restart.start()
        closed.wait()

    @property
    def endpoint(self) -> str:
        """Base URL for `OTEL_EXPORTER_OTLP_ENDPOINT` (the exporter adds `/v1/traces`)."""
        return f"http://127.0.0.1:{self._port}"

    def __enter__(self) -> OtlpStub:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._restart is not None:
            self._restart.join()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


# --- normalization -----------------------------------------------------------------------------

# Dropped from the resource: the version of the SDK and the random id of the process.
_DROPPED_RESOURCE: Final = frozenset({"telemetry.distro.version", "service.instance.id"})
_SPAN_FIELDS: Final = (
    "traceId",
    "spanId",
    "parentSpanId",
    "name",
    "kind",
    "attributes",
    "events",
    "links",
    "status",
)
_TIME_FIELDS: Final = ("startTimeUnixNano", "endTimeUnixNano", "timeUnixNano")
_NOISE_FIELDS: Final = ("flags", "traceState")


def _sort_attributes(owner: Json) -> None:
    owner["attributes"] = sorted(owner.get("attributes", []), key=lambda a: a["key"])


def _is_noise(key: str) -> bool:
    return key.startswith("dropped") or key in _TIME_FIELDS or key in _NOISE_FIELDS


class _Ids:
    """Ids by order of appearance, as fixed-width hex: `00…01`, `00…02`, ... ("" stays "")."""

    def __init__(self, width: int) -> None:
        self._width = width
        self._seen: dict[str, str] = {}

    def __call__(self, raw: str) -> str:
        if not raw:
            return ""
        if raw not in self._seen:
            self._seen[raw] = f"{len(self._seen) + 1:0{self._width}x}"
        return self._seen[raw]


def _hex(value: str) -> str:
    """OTLP/JSON of protobuf bytes is base64: the id as lowercase hex ("" for no id)."""
    return base64.b64decode(value).hex()


def _sibling_key(span: Json) -> tuple[int, str]:
    return (int(span.get("startTimeUnixNano", 0)), span["name"])


def _structural_order(spans: list[Json]) -> list[Json]:
    """Parents before their children (depth first); siblings by start time, then name.

    A span whose parent is not in `spans` (another scope, or none) is a top of this list.
    """
    known = {s["spanId"] for s in spans}
    children: dict[str, list[Json]] = {}
    tops: list[Json] = []
    for span in sorted(spans, key=_sibling_key):
        parent = span.get("parentSpanId", "")
        if parent in known:
            children.setdefault(parent, []).append(span)
        else:
            tops.append(span)
    ordered: list[Json] = []
    pending = list(reversed(tops))
    while pending:
        span = pending.pop()
        ordered.append(span)
        pending.extend(reversed(children.get(span["spanId"], [])))
    return ordered


def _neutral_distro(resource: Json, distro: str) -> None:
    """Check `telemetry.distro.name` is the declared one and replace it by the placeholder."""
    for attribute in resource["attributes"]:
        if attribute["key"] == "telemetry.distro.name":
            found = attribute["value"].get("stringValue")
            if found != distro:
                raise ValueError(
                    f"telemetry.distro.name is {found!r}, the driver declares {distro!r}"
                )
            attribute["value"] = {"stringValue": DISTRO_PLACEHOLDER}
            return
    raise ValueError(f"the resource has no telemetry.distro.name (the driver declares {distro!r})")


def normalize(
    requests: list[ExportTraceServiceRequest],
    profile: str = "full",
    distro: str | None = None,
    scope: str | None = None,
    scores: list[ScoreRequest] | None = None,
    warnings: dict[str, int] | None = None,
) -> Json:
    """The canonical JSON of what a driver exported (sdk-spec section 7.4).

    It keeps the OTLP/JSON structure (`resourceSpans` > `scopeSpans` > `spans`), with ids
    renumbered by order of appearance, no time fields and sorted attributes. `profile` `common`
    also drops what only the Python SDK produces (the item identity attributes). With `distro`,
    the resource MUST carry that `telemetry.distro.name`; it is then written as
    `DISTRO_PLACEHOLDER`, so goldens are the same for every SDK. With `scope`, a scope of that
    name (the one the SDK uses for its own spans) is written as `SDK_SCOPE`. With `scores`, the
    document also has a `scores` list (`_normalize_scores`), and with `warnings` their count by
    score name.
    """
    groups: dict[str, tuple[Json, dict[str, list[Json]]]] = {}
    for request in requests:
        for rs in MessageToDict(request, use_integers_for_enums=True).get("resourceSpans", []):
            resource: Json = {
                "attributes": [
                    a
                    for a in rs.get("resource", {}).get("attributes", [])
                    if not a["key"].startswith("telemetry.sdk.")
                    and a["key"] not in _DROPPED_RESOURCE
                ]
            }
            if distro is not None:
                _neutral_distro(resource, distro)
            _sort_attributes(resource)
            _, scopes = groups.setdefault(json.dumps(resource, sort_keys=True), (resource, {}))
            for ss in rs.get("scopeSpans", []):
                name = ss.get("scope", {}).get("name", "")
                spans = scopes.setdefault(SDK_SCOPE if name == scope else name, [])
                spans.extend(ss.get("spans", []))
    traces, span_ids = _Ids(32), _Ids(16)
    resource_spans: list[Json] = []
    for key in sorted(groups):
        group_resource, scopes = groups[key]
        scope_spans: list[Json] = [
            {"scope": {"name": name}, "spans": _structural_order(scopes[name])}
            for name in sorted(scopes)
            if scopes[name]
        ]
        if scope_spans:
            resource_spans.append({"resource": group_resource, "scopeSpans": scope_spans})
    spans_in_order = [s for rs in resource_spans for ss in rs["scopeSpans"] for s in ss["spans"]]
    for span in spans_in_order:  # own ids first, so a parent is numbered before its children
        span["spanId"] = span_ids(_hex(span["spanId"]))
        span["traceId"] = traces(_hex(span["traceId"]))
    for span in spans_in_order:
        _finish(span, profile, span_ids, traces)
    document: Json = {"resourceSpans": resource_spans}
    if scores:
        document["scores"] = _normalize_scores(scores, span_ids, traces)
    if warnings:
        document["warnings"] = dict(sorted(warnings.items()))
    return document


def _normalize_scores(requests: list[ScoreRequest], span_ids: _Ids, traces: _Ids) -> list[Json]:
    """One record per score received, with the headers, the status answered and the attempts.

    Ids are renumbered with the tables of the spans. Batching and order are not part of the
    contract: identical sends are one record with their number in `attempts`, sorted by name.
    """
    records: dict[str, Json] = {}
    for request in requests:
        if list(request.body) != ["scores"]:
            raise ValueError(f"a score request has the keys {list(request.body)}")
        for sent in request.body["scores"]:
            entry = dict(sorted(sent.items()))
            if "traceId" in entry:
                entry["traceId"] = traces(entry["traceId"])
            if "spanId" in entry:
                entry["spanId"] = span_ids(entry["spanId"])
            record: Json = {
                "authorization": request.authorization,
                "contentType": request.content_type,
                "answered": request.status,
                "entry": entry,
            }
            kept = records.setdefault(json.dumps(record, sort_keys=True), record)
            kept["attempts"] = kept.get("attempts", 0) + 1
    return sorted(records.values(), key=lambda r: (r["entry"]["field"], r["answered"] or 0))


# Lines a driver writes to its standard error around the scores it sends.
_SCORE_MARK: Final = "@score "
_WARNING_MARK: Final = "@warning "


def _secrets(spec: Json) -> list[str]:
    """The keys of the scenario: the bearer tokens of `OTEL_EXPORTER_OTLP_HEADERS`."""
    headers = spec["env"].get("OTEL_EXPORTER_OTLP_HEADERS", "")
    return [h.split("%20")[-1] for h in headers.split(",") if h.startswith("Authorization=")]


def _private_texts(steps: list[Json]) -> list[str]:
    """The texts and comments of the `score` steps, which no warning may hold."""
    found: list[str] = []
    for step in steps:
        if step["op"] == "score":
            found.extend(v for v in (step["value"], step.get("comment")) if isinstance(v, str))
        found.extend(_private_texts(step.get("steps", [])))
    return found


def _score_warnings(spec: Json, stdout: str, stderr: str) -> dict[str, int]:
    """The warnings the driver reported, by the score they follow.

    Fails if a key of the scenario is anywhere in the output of the driver, or a text or comment
    of a score is in a warning.
    """
    if any(key in stdout or key in stderr for key in _secrets(spec)):
        raise RuntimeError("the key is in the output of the driver")
    private = _private_texts(spec["steps"])
    counts: dict[str, int] = {}
    score_name = None
    for line in stderr.splitlines():
        if line.startswith(_SCORE_MARK):
            score_name = line.removeprefix(_SCORE_MARK)
        elif line.startswith(_WARNING_MARK) and score_name is not None:
            message = json.loads(line.removeprefix(_WARNING_MARK))
            if any(text in message for text in private):
                raise RuntimeError(f"the warning of {score_name} holds its text or comment")
            counts[score_name] = counts.get(score_name, 0) + 1
    return counts


def _finish(span: Json, profile: str, span_ids: _Ids, traces: _Ids) -> None:
    span["parentSpanId"] = span_ids(_hex(span["parentSpanId"])) if "parentSpanId" in span else ""
    for link in span.get("links", []):
        link["traceId"] = traces(_hex(link["traceId"]))
        link["spanId"] = span_ids(_hex(link["spanId"]))
    selection = any(a["key"] == "ctxflow.selection.name" for a in span.get("attributes", []))
    if profile == "common" and not selection:
        span["attributes"] = [
            a for a in span.get("attributes", []) if a["key"] not in PYTHON_ONLY_ATTRIBUTES
        ]
    for event in span.get("events", []):
        if event.get("name") == "exception":  # type, stacktrace and escaped depend on the language
            event["attributes"] = [
                a for a in event.get("attributes", []) if a["key"] == "exception.message"
            ]
    for owner in (span, *span.get("events", []), *span.get("links", [])):
        _sort_attributes(owner)
        for key in [k for k in owner if _is_noise(k)]:
            del owner[key]
    ordered = {k: span[k] for k in _SPAN_FIELDS if span.get(k) not in (None, {})}
    ordered.setdefault("parentSpanId", "")
    span.clear()
    span.update({k: ordered[k] for k in _SPAN_FIELDS if k in ordered})


# --- driver runner -----------------------------------------------------------------------------


_PROXY_VARIABLES: Final = ("http_proxy", "https_proxy", "all_proxy")


@dataclass(frozen=True)
class Played:
    """What one driver run exported, and what `driver.json` says about the driver."""

    requests: list[ExportTraceServiceRequest]
    profile: str
    distro: str
    scope: str | None = None
    scores: list[ScoreRequest] = field(default_factory=list)
    warnings: dict[str, int] = field(default_factory=dict)

    def normalized(self, profile: str | None = None) -> Json:
        """The normalized JSON, in `profile` (default: the driver's)."""
        return normalize(
            self.requests,
            profile or self.profile,
            self.distro,
            self.scope,
            self.scores,
            self.warnings,
        )


def play(scenario: Path, driver: str = REFERENCE_DRIVER) -> Played:
    """Play `scenario` with `drivers/<driver>` against a fresh stub.

    The driver environment is the harness one without any `CTXFLOW_*`, `OTEL_*` or proxy variable,
    plus the scenario `env`, plus `OTEL_EXPORTER_OTLP_ENDPOINT` (the stub) and `NO_PROXY`. The
    driver runs in its own directory and gets the scenario path as its only argument. A driver
    that fails, or that exports no span, is an error.
    """
    directory = DRIVERS / driver
    config = json.loads((directory / "driver.json").read_text(encoding="utf-8"))
    command = [sys.executable if c == "{python}" else c for c in config["command"]]
    spec = json.loads(scenario.read_text(encoding="utf-8"))
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CTXFLOW_", "OTEL_")) and k.lower() not in _PROXY_VARIABLES
    }
    with OtlpStub(spec.get("scoreFaults")) as stub:
        env.update(spec["env"])
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = stub.endpoint
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        done = subprocess.run(
            [*command, str(scenario.resolve())],
            cwd=directory,
            env=env,
            capture_output=True,
            text=True,
            timeout=DRIVER_TIMEOUT_S,
        )
        warnings = _score_warnings(spec, done.stdout, done.stderr)
        if done.returncode != 0:
            raise RuntimeError(f"driver {driver} failed on {scenario.name}:\n{done.stderr[-2000:]}")
        if not any(rs.scope_spans for r in stub.requests for rs in r.resource_spans):
            raise RuntimeError(f"driver {driver} exported no span for {scenario.name}")
        return Played(
            stub.requests,
            config["profile"],
            config["distro"],
            config.get("scope"),
            stub.scores,
            warnings,
        )


def run_driver(scenario: Path, driver: str = REFERENCE_DRIVER, profile: str | None = None) -> Json:
    """The normalized JSON of `scenario` played by `driver` (`profile`: default the driver's)."""
    return play(scenario, driver).normalized(profile)


def dump(document: Json) -> str:
    """The golden text: two-space indent, keys in the order `normalize` made, final newline."""
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def all_scenarios() -> list[Path]:
    """Every scenario file, sorted by name (`schema.json` and the goldens are not scenarios)."""
    return sorted(
        p for p in SCENARIOS.glob("*.json") if p.name != "schema.json" and ".golden." not in p.name
    )


def drivers_of(scenario: Path) -> list[str] | None:
    """The drivers a scenario is restricted to (its `drivers` field), or None for every driver."""
    drivers = json.loads(scenario.read_text(encoding="utf-8")).get("drivers")
    return None if drivers is None else list(drivers)


def plays(scenario: Path, driver: str) -> bool:
    """Whether `driver` plays `scenario` (a scenario without `drivers` is played by all)."""
    drivers = drivers_of(scenario)
    return drivers is None or driver in drivers


def scenario_files(driver: str = REFERENCE_DRIVER) -> list[Path]:
    """The scenario files `driver` plays, sorted by name (default: the reference driver)."""
    return [p for p in all_scenarios() if plays(p, driver)]


def golden_path(scenario: Path, profile: str = "full") -> Path:
    """Where the golden of `scenario` lives: `<name>.golden.json`, or `.common.golden.json`."""
    suffix = ".golden.json" if profile == "full" else f".{profile}.golden.json"
    return scenario.with_name(scenario.stem + suffix)


def _fixed_goldens() -> set[Path]:
    """Goldens of the scenarios the reference driver does not play (written by hand)."""
    fixed: set[Path] = set()
    for scenario in all_scenarios():
        for driver in drivers_of(scenario) or []:
            if driver != REFERENCE_DRIVER:
                config = json.loads((DRIVERS / driver / "driver.json").read_text(encoding="utf-8"))
                fixed.add(golden_path(scenario, config["profile"]))
    return fixed


def gen(check: bool) -> int:
    """Write the goldens with the reference driver, or (check) report stale and orphan ones."""
    problems = 0
    expected: set[Path] = set()
    for scenario in scenario_files():
        played = play(scenario)
        for profile in PROFILES:
            target = golden_path(scenario, profile)
            expected.add(target)
            text = dump(played.normalized(profile))
            if not check:
                target.write_text(text, encoding="utf-8")
            elif not target.exists() or target.read_text(encoding="utf-8") != text:
                print(f"stale: {target.relative_to(ROOT)} (run `make gen`)", file=sys.stderr)
                problems += 1
    if check:
        expected |= _fixed_goldens()
        for orphan in sorted(set(SCENARIOS.glob("*.golden.json")) - expected):
            print(f"orphan golden: {orphan.relative_to(ROOT)} (no scenario)", file=sys.stderr)
            problems += 1
    return 1 if problems else 0


def compare(driver: str, scenarios: list[Path]) -> int:
    """Play each scenario with `driver`; print a diff against the golden of its profile."""
    failed = 0
    for scenario in scenarios or all_scenarios():
        if not plays(scenario, driver):
            print(f"skip {scenario.stem} ({driver} is not in the drivers of the scenario)")
            continue
        played = play(scenario, driver)
        profile = played.profile
        target = golden_path(scenario, profile)
        want = target.read_text(encoding="utf-8")
        got = dump(played.normalized())
        if got != want:
            failed += 1
            diff = difflib.unified_diff(
                want.splitlines(),
                got.splitlines(),
                target.name,
                f"{driver}:{scenario.stem}",
                lineterm="",
            )
            print("\n".join(diff), file=sys.stderr)
            print(f"FAIL {scenario.stem} ({driver}, profile {profile})", file=sys.stderr)
        else:
            print(f"ok   {scenario.stem} ({driver}, profile {profile})")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="play one scenario and print the normalized JSON")
    run.add_argument("scenario", type=Path)
    run.add_argument("--driver", default=REFERENCE_DRIVER)
    run.add_argument("--profile", choices=PROFILES, help="default: the one in driver.json")
    run.add_argument("--out", type=Path)
    generate = sub.add_parser("gen", help="regenerate the goldens with the reference driver")
    generate.add_argument("--check", action="store_true", help="fail if a golden is stale")
    comp = sub.add_parser(
        "compare", help="play scenarios with a driver and diff against the golden"
    )
    comp.add_argument("driver")
    comp.add_argument("scenarios", nargs="*", type=Path, help="default: all")
    args = parser.parse_args(argv)
    if args.command == "gen":
        return gen(args.check)
    if args.command == "compare":
        return compare(args.driver, args.scenarios)
    text = dump(run_driver(args.scenario, args.driver, args.profile))
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
