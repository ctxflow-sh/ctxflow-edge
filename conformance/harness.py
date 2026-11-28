"""SDK conformance harness: an OTLP/HTTP stub, the normalization and the driver runner (tier 2).

A driver plays one scenario (`conformance/scenarios/<name>.json`) and exports it to the stub; the
stub normalizes what it received. `docs/sdk-spec.md`, section 7, is the specification.

Usage:
    python conformance/harness.py run <scenario> [--driver python] [--out FILE]
    python conformance/harness.py gen [--check]    regenerate (or check) the goldens

`run` prints (or writes) the normalized JSON. `gen` plays every scenario with the reference
(Python) driver and writes `<name>.golden.json` next to it; with `--check` it fails if a committed
golden differs.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import subprocess
import sys
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

# What an SDK other than Python does not produce (sdk-spec section 1): the usage span and the
# read-side item identity of retrieval spans.
USAGE_SPAN: Final = "ctxflow.usage"
PYTHON_ONLY_ATTRIBUTES: Final = frozenset(
    {
        "ctxflow.retrieval.item_ids",
        "ctxflow.retrieval.item_hashes",
        "ctxflow.retrieval.item_verifiable",
    }
)
PROFILES: Final = ("full", "common")

Json = dict[str, Any]


class OtlpStub:
    """An OTLP/HTTP receiver on a free local port; keeps every `ExportTraceServiceRequest`."""

    def __init__(self) -> None:
        """Bind a free port on 127.0.0.1 (not started yet)."""
        self.requests: list[ExportTraceServiceRequest] = []
        lock = threading.Lock()
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                encoding = self.headers.get("Content-Encoding", "identity")
                if encoding == "gzip":
                    body = gzip.decompress(body)
                elif encoding == "deflate":
                    body = zlib.decompress(body)
                elif encoding != "identity":
                    self.send_error(415, "unsupported Content-Encoding")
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

            def log_message(self, format: str, *args: object) -> None:
                """Keep the output quiet."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def endpoint(self) -> str:
        """Base URL for `OTEL_EXPORTER_OTLP_ENDPOINT` (the exporter adds `/v1/traces`)."""
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> OtlpStub:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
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


def _span_order(span: Json) -> tuple[int, int, str]:
    return (
        int(span.get("startTimeUnixNano", 0)),
        int(span.get("endTimeUnixNano", 0)),
        span["name"],
    )


def _keep(span: Json, profile: str) -> bool:
    return not (profile == "common" and span["name"] == USAGE_SPAN)


def normalize(requests: list[ExportTraceServiceRequest], profile: str = "full") -> Json:
    """The canonical JSON of what a driver exported (sdk-spec section 7.4).

    It keeps the OTLP/JSON structure (`resourceSpans` > `scopeSpans` > `spans`), with ids
    renumbered by order of appearance, no time fields and sorted attributes. `profile` `common`
    also drops what only the Python SDK produces (the `ctxflow.usage` span and the item identity
    attributes).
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
            _sort_attributes(resource)
            _, scopes = groups.setdefault(json.dumps(resource, sort_keys=True), (resource, {}))
            for ss in rs.get("scopeSpans", []):
                spans = scopes.setdefault(ss.get("scope", {}).get("name", ""), [])
                spans.extend(s for s in ss.get("spans", []) if _keep(s, profile))
    traces, span_ids = _Ids(32), _Ids(16)
    resource_spans: list[Json] = []
    for key in sorted(groups):
        group_resource, scopes = groups[key]
        scope_spans: list[Json] = [
            {"scope": {"name": name}, "spans": sorted(scopes[name], key=_span_order)}
            for name in sorted(scopes)
        ]
        resource_spans.append({"resource": group_resource, "scopeSpans": scope_spans})
    spans_in_order = [s for rs in resource_spans for ss in rs["scopeSpans"] for s in ss["spans"]]
    for span in spans_in_order:  # own ids first, so a parent is numbered before its children
        span["spanId"] = span_ids(_hex(span["spanId"]))
        span["traceId"] = traces(_hex(span["traceId"]))
    for span in spans_in_order:
        _finish(span, profile, span_ids, traces)
    return {"resourceSpans": resource_spans}


def _finish(span: Json, profile: str, span_ids: _Ids, traces: _Ids) -> None:
    span["parentSpanId"] = span_ids(_hex(span["parentSpanId"])) if "parentSpanId" in span else ""
    for link in span.get("links", []):
        link["traceId"] = traces(_hex(link["traceId"]))
        link["spanId"] = span_ids(_hex(link["spanId"]))
    if profile == "common":
        span["attributes"] = [
            a for a in span.get("attributes", []) if a["key"] not in PYTHON_ONLY_ATTRIBUTES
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


def run_driver(scenario: Path, driver: str = REFERENCE_DRIVER, profile: str | None = None) -> Json:
    """Play `scenario` with `drivers/<driver>` against a fresh stub and return the normalized JSON.

    The driver environment is the harness one without any `CTXFLOW_*` or `OTEL_*` variable, plus
    the scenario `env`, plus `OTEL_EXPORTER_OTLP_ENDPOINT` (the stub). The driver runs in its own
    directory and gets the scenario path as its only argument.
    """
    directory = DRIVERS / driver
    config = json.loads((directory / "driver.json").read_text(encoding="utf-8"))
    command = [sys.executable if c == "{python}" else c for c in config["command"]]
    spec = json.loads(scenario.read_text(encoding="utf-8"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CTXFLOW_", "OTEL_"))}
    with OtlpStub() as stub:
        env.update(spec["env"])
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = stub.endpoint
        done = subprocess.run(
            [*command, str(scenario.resolve())],
            cwd=directory,
            env=env,
            capture_output=True,
            text=True,
            timeout=DRIVER_TIMEOUT_S,
        )
        if done.returncode != 0:
            raise RuntimeError(f"driver {driver} failed on {scenario.name}:\n{done.stderr[-2000:]}")
        return normalize(stub.requests, profile or config["profile"])


def dump(document: Json) -> str:
    """The golden text: two-space indent, keys in the order `normalize` made, final newline."""
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def scenario_files() -> list[Path]:
    """The scenario files, sorted by name (`schema.json` and the goldens are not scenarios)."""
    return sorted(
        p for p in SCENARIOS.glob("*.json") if p.name != "schema.json" and ".golden." not in p.name
    )


def golden_path(scenario: Path) -> Path:
    """Where the golden of `scenario` lives."""
    return scenario.with_name(f"{scenario.stem}.golden.json")


def gen(check: bool) -> int:
    """Write the goldens with the reference driver, or (check) report the stale ones."""
    stale = 0
    for scenario in scenario_files():
        text = dump(run_driver(scenario))
        target = golden_path(scenario)
        if check:
            if not target.exists() or target.read_text(encoding="utf-8") != text:
                print(f"stale: {target.relative_to(ROOT)} (run `make gen`)", file=sys.stderr)
                stale += 1
        else:
            target.write_text(text, encoding="utf-8")
    return 1 if stale else 0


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
    args = parser.parse_args(argv)
    if args.command == "gen":
        return gen(args.check)
    text = dump(run_driver(args.scenario, args.driver, args.profile))
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
