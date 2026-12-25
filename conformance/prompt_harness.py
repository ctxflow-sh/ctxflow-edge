"""Conformance of `prompt()`: a fake server, the driver runner and the checks, for every SDK.

A driver (`prompt_command` of `conformance/drivers/<language>/driver.json`) gets the path of a
script as its only argument, with the environment of the case. It calls the start-up of the SDK,
plays `steps` with the public API and prints one JSON object on its last line:

- `results`: one object for each `prompt`, `requests`, `until` and `headers` step, in the order
  the steps start (a block before its children).
- `warnings`: the warnings of the SDK logger; `log`: every log record of the process, as text.

Steps of the script (`expect` is for the harness; a driver ignores it):

- `{op: prompt, name, key?, fallback?, async?, steps?, render?}`, or `args` in place of `name`,
  `key` and `fallback` (the arguments as they are). The block runs `render(**render)` if given,
  then `steps`. Result: `name`, `version`, `text`, `rendered`, `ms` (time to enter the block),
  `raised` (the `raise` step left the block), or `error` (`unavailable`: the error of a failed
  download; `value` or `type`: a bad value or a bad type; `argument`: a language with one error
  for both) with `message`.
- `{op: advance, seconds}`: move forward the clock that the SDK reads. Nothing waits.
- `{op: requests}`: wait until `GET {control}/_control/requests` is at least `expect` (5 s at most),
  then 0.3 s more. Result: `count`.
- `{op: until, name}`: run the block again and again until it gives `expect.version` (5 s at most).
  Result: `version`.
- `{op: span, name, steps}`, `{op: conversation, id, steps}`, `{op: baggage, entries, steps}`
  (incoming baggage), `{op: raise}` (an error of the application).
- `{op: headers}`: result: `headers`, what the propagators inject, and `baggage`, its entries.
- `{op: overlap, blocks: [first, second]}`: two `prompt` steps, siblings, open at the same time.
  Both enter; then `first` runs its steps and ends; then `second` runs its steps and ends. Their
  steps are only `span`. Results: `first`, then `second`.
- `{op: defer, steps}`: start work here, in the context of this point (a task, a promise chain),
  that runs `steps` (only `span`) at the next `{op: resume}`, which also waits for it.

- `{op: open, id, name}` and `{op: close, id}`: start and end a block by hand, in the context of the
  script, so that two blocks of one context can end in any order. `open` gives a result as `prompt`.
- `{op: capture, id}`: keep the context of this point. `{op: attach, id, steps}`: run `steps` with
  that context attached, then detach it.

A case with `form` needs a way to write blocks that not every language has: a driver that lacks it
names it in `prompt_skips` (`driver.json`: form, or vector group -> reason), and it is skipped.

A case with `refresh` (`background` or `inline`) is only for a driver whose `prompt_refresh`
(`driver.json`: how an old copy is refreshed) is the same.

Usage: `python conformance/prompt_harness.py [driver]` plays the behaviour cases and the vectors.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final

from harness import read_chunked
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

ROOT: Final = Path(__file__).resolve().parents[1]
DRIVERS: Final = ROOT / "conformance" / "drivers"
BEHAVIOUR: Final = ROOT / "conformance" / "prompt" / "behaviour.json"
VECTORS: Final = ROOT / "packages/semconv/src/ctxflow_semconv/conformance/prompt.json"
TIMEOUT_S: Final = 60
# A block that does not wait for the network enters in less than this.
AT_ONCE_MS: Final = 1000
_KEY: Final = "test-core-key"
_PROXIES: Final = ("http_proxy", "https_proxy", "all_proxy")
_TRACE_HEADERS: Final = ("traceparent", "tracestate", "baggage")
_RECORDED: Final = ("prompt", "open", "requests", "until", "headers")

# The error of an `expect` -> the kinds a driver may report.
_ERRORS: Final = {
    "unavailable": ("unavailable",),
    "argument": ("value", "type", "argument"),
    "missing": ("value", "argument"),
    "type": ("type", "argument"),
}

Json = dict[str, Any]


@dataclass
class Observed:
    """What one driver run did, as the driver and the server saw it."""

    output: Json
    printed: str
    requests: list[Json] = field(default_factory=list)
    spans: list[Json] = field(default_factory=list)


class _Server:
    """Answers `GET .../prompts/{name}` from a script and takes OTLP/HTTP protobuf spans."""

    def __init__(self, prompts: dict[str, list[Json]]) -> None:
        self.requests: list[Json] = []
        self.spans: list[Json] = []
        lock = threading.Lock()
        requests, spans = self.requests, self.spans
        served: dict[str, int] = {}
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: bytes, headers: dict[str, str]) -> None:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/_control/requests":
                    self._send(200, str(len(requests)).encode(), {})
                    return
                name = self.path.rsplit("/", 1)[-1]
                headers = {k.lower(): v for k, v in self.headers.items()}
                with lock:
                    requests.append({"method": "GET", "path": self.path, "headers": headers})
                    script = prompts.get(name, [{"status": 404}])
                    answer = script[min(served.get(name, 0), len(script) - 1)]
                    served[name] = served.get(name, 0) + 1
                time.sleep(answer.get("delay_ms", 0) / 1000)
                if answer.get("drop"):
                    self.close_connection = True
                    return
                raw = answer.get("body", "")
                body = (raw if isinstance(raw, str) else json.dumps(raw)).encode()
                body += b" " * answer.get("padding_bytes", 0)
                if answer["status"] == 304:
                    body = b""
                sent = {"Content-Type": "application/json"}
                if "etag" in answer:
                    sent["ETag"] = answer["etag"]
                    sent["Cache-Control"] = "private, no-cache"
                if "location" in answer:
                    sent["Location"] = answer["location"].replace("{server}", server.url)
                try:
                    self._send(answer["status"], body, sent)
                except ConnectionError:  # a client may stop reading a body that is too large
                    self.close_connection = True

            def do_POST(self) -> None:
                if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                    body = read_chunked(self.rfile)
                else:
                    body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path.endswith("/v1/traces") or self.path.endswith("/intake"):
                    export = ExportTraceServiceRequest.FromString(body)
                    with lock:
                        spans.extend(
                            {
                                "name": span.name,
                                "attributes": {
                                    a.key: getattr(a.value, a.value.WhichOneof("value") or "")
                                    for a in span.attributes
                                },
                            }
                            for resource in export.resource_spans
                            for scope in resource.scope_spans
                            for span in scope.spans
                        )
                else:
                    with lock:
                        requests.append({"method": "POST", "path": self.path, "headers": {}})
                self._send(200, b"", {"Content-Type": "application/x-protobuf"})

            def log_message(self, format: str, *args: object) -> None:
                """Keep the output quiet."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _Server:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


def play(case: Json, driver: str = "python") -> Observed:
    """Run the steps of `case` with `drivers/<driver>` against a fresh server."""
    directory = DRIVERS / driver
    config = driver_config(driver)
    command = [sys.executable if c == "{python}" else c for c in config["prompt_command"]]
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CTXFLOW_", "OTEL_")) and k.lower() not in _PROXIES
    }
    with _Server(case["prompts"]) as server, socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))  # bound and not listening: connections are refused
        refused = f"http://127.0.0.1:{closed.getsockname()[1]}"
        for key, value in case["env"].items():
            env[key] = value.replace("{server}", server.url).replace("{closed}", refused)
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        with tempfile.TemporaryDirectory() as scratch:
            script = Path(scratch) / "script.json"
            script.write_text(json.dumps({"control": server.url, "steps": case["steps"]}))
            done = subprocess.run(
                [*command, str(script)],
                cwd=directory,
                env=env,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
            )
        if done.returncode != 0:
            raise RuntimeError(f"driver {driver} failed:\n{done.stderr[-3000:]}")
        output = json.loads(done.stdout.splitlines()[-1])
        printed = done.stdout + done.stderr
        return Observed(output, printed, server.requests, server.spans)


def driver_config(driver: str) -> Json:
    """The `driver.json` of a driver."""
    config: Json = json.loads((DRIVERS / driver / "driver.json").read_text(encoding="utf-8"))
    return config


def skip_reason(case: Json, driver: str) -> str | None:
    """Why `driver` does not play `case` (or the vector group), or None if it does."""
    config = driver_config(driver)
    if "refresh" in case and case["refresh"] != config["prompt_refresh"]:
        return f"the refresh of an old copy is {config['prompt_refresh']}"
    skips: dict[str, str] = config.get("prompt_skips", {})
    return skips.get(case.get("form") or case["name"])


def expectations(steps: list[Json]) -> list[Json]:
    """The steps that give a result, in the order of the results."""
    found: list[Json] = []
    for step in steps:
        if step["op"] in _RECORDED:
            found.append(step)
        found.extend(expectations(step.get("blocks", []) + step.get("steps", [])))
    return found


def check_step(step: Json, got: Json) -> list[str]:
    """The differences between the `expect` of a step and its result."""
    want = step.get("expect")
    where = f"{step['op']} {step.get('name', step.get('args', ''))}"
    if step["op"] == "requests":
        ok = got.get("count") == want
        return [] if ok else [f"{where}: expected {want} requests so far, got {got.get('count')}"]
    if step["op"] == "headers":
        text = json.dumps(got)
        return [f"{where}: a prompt mark left the process: {text}"] if "prompt" in text else []
    assert want is not None
    problems: list[str] = []
    if "error" in want:
        allowed = _ERRORS[want["error"]]
        if got.get("error") not in allowed:
            problems.append(f"{where}: expected an error {allowed}, got {got}")
        elif "names" in want and want["names"] not in got.get("message", ""):
            problems.append(f"{where}: the error does not name {want['names']!r}: {got}")
    else:
        for key in ("version", "text", "rendered"):
            if key in want and (key not in got or got[key] != want[key]):
                problems.append(f"{where}: expected {key} {want[key]!r}, got {got}")
        if step["op"] in ("prompt", "open") and "name" in step and got.get("name") != step["name"]:
            problems.append(f"{where}: the value of the block has no name {step['name']!r}: {got}")
    if want.get("raised") and not got.get("raised"):
        problems.append(f"{where}: the error of the application did not leave the block: {got}")
    if "max_ms" in want and got.get("ms", want["max_ms"]) >= want["max_ms"]:
        problems.append(f"{where}: the block took {got.get('ms')} ms, over {want['max_ms']}")
    if want.get("at_once") and got.get("ms", AT_ONCE_MS) >= AT_ONCE_MS:
        problems.append(f"{where}: the block waited {got.get('ms')} ms, expected no wait")
    return problems


def check(case: Json, seen: Observed) -> list[str]:
    """Everything of `case` that `seen` does not satisfy (empty: the case passes)."""
    steps = expectations(case["steps"])
    results = seen.output["results"]
    if len(results) != len(steps):
        return [f"{len(results)} results for {len(steps)} steps: {results}"]
    problems = [p for s, r in zip(steps, results, strict=True) for p in check_step(s, r)]
    requests = [
        {
            "path": r["path"],
            "authorization": r["headers"].get("authorization"),
            "if_none_match": r["headers"].get("if-none-match"),
        }
        for r in seen.requests
    ]
    if "requests" in case and requests != case["requests"]:
        problems.append(f"requests: expected {case['requests']}, got {requests}")
    for request in seen.requests:
        sent = [h for h in _TRACE_HEADERS if h in request["headers"]]
        if sent:
            problems.append(f"the download carries {sent}: {request['path']}")
    warnings = seen.output["warnings"]
    if "warnings" in case and len(warnings) != case["warnings"]:
        problems.append(f"expected {case['warnings']} warnings, got {warnings}")
    everything = seen.output["log"] + seen.printed
    for name in (_KEY, "test-otlp-key"):
        if name in everything:
            problems.append(f"the key {name} is in a log, a warning or an error")
    if "spans" in case:
        problems += _check_spans(case, seen.spans)
    return problems


def _check_spans(case: Json, spans: list[Json]) -> list[str]:
    """The exported spans are exactly the named ones, each with exactly the named prompt marks."""
    got = {
        s["name"]: {k: v for k, v in s["attributes"].items() if k.startswith("ctxflow.prompt.")}
        for s in spans
    }
    problems: list[str] = []
    if len(spans) != len(case["spans"]) or set(got) != set(case["spans"]):
        problems.append(
            f"spans: expected {sorted(case['spans'])}, got {[s['name'] for s in spans]}"
        )
    for name, marks in case["spans"].items():
        if name in got and got[name] != marks:
            problems.append(f"span {name}: expected marks {marks}, got {got[name]}")
    for s in spans:
        for key, value in s["attributes"].items():
            if key.startswith("ctxflow.") and "served text" in str(value):
                problems.append(f"span {s['name']}: the text of the prompt is in {key}")
    return problems


def behaviour_cases() -> list[Json]:
    """The cases of `prompt/behaviour.json`."""
    cases: list[Json] = json.loads(BEHAVIOUR.read_text(encoding="utf-8"))["cases"]
    return cases


def vectors() -> Json:
    """The vectors of `prompt.json`."""
    document: Json = json.loads(VECTORS.read_text(encoding="utf-8"))
    return document


def _served(seed: str, variants: list[Json]) -> list[Json]:
    body = {"name": "p", "seed": seed, "variants": variants}
    return [{"status": 200, "etag": '"v"', "body": body}]


def vector_case(group: str, cases: list[Json]) -> Json:
    """One script for a group of vectors: one `prompt` step per vector, in their order."""
    prompts: dict[str, list[Json]] = {}
    steps: list[Json] = []
    for i, v in enumerate(cases):
        name = f"{group}-{i}"
        step: Json = {"op": "prompt", "name": name}
        if group in ("assignment", "surrogates"):
            variants = [{**x, "text": f"v{x['version']}"} for x in v["variants"]]
            prompts[name] = _served(v["seed"], variants)
            step["key"] = v["key"]
            step["expect"] = {"version": v["version"], "text": f"v{v['version']}"}
        elif group == "text":
            prompts[name] = _served("s", [{"version": 1, "weight": 100, "text": v["text"]}])
            step["render"] = v["variables"]
            want = v["expected"]
            step["expect"] = (
                {"error": want["error"], "names": want["variable"]}
                if "error" in want
                else {"version": 1, "text": v["text"], "rendered": want["rendered"]}
            )
        elif group == "arguments":
            step = {"op": "prompt", "args": v["args"]}
            want = v["expected"]
            step["expect"] = (
                {"error": "argument", "names": want["error"]}
                if "error" in want
                else {"version": None, "text": v["args"]["fallback"]}
            )
        else:
            answer: Json = {k: v[k] for k in ("status", "body", "padding_bytes") if k in v}
            prompts[name] = [{"etag": '"v"', **answer}]
            step["fallback"] = "local text"
            want = v["expected"]
            step["expect"] = (
                {"version": None, "text": "local text"} if "refused" in want else dict(want)
            )
        steps.append(step)
    env = {
        "CTXFLOW_CORE_ENDPOINT": "{server}",
        "CTXFLOW_API_KEY": _KEY,
        "OTEL_EXPORTER_OTLP_ENDPOINT": "{server}/collector",
    }
    return {"name": group, "env": env, "prompts": prompts, "steps": steps}


VECTOR_GROUPS: Final = ("assignment", "surrogates", "text", "arguments", "bodies")


def main(argv: list[str]) -> int:
    """Play every case and vector with the driver `argv[0]` (default: python)."""
    driver = argv[0] if argv else "python"
    scripts = behaviour_cases() + [vector_case(g, vectors()[g]) for g in VECTOR_GROUPS]
    failed = 0
    for script in scripts:
        if reason := skip_reason(script, driver):
            print(f"skip {script['name']} ({driver}: {reason})")
            continue
        problems = check(script, play(script, driver))
        failed += bool(problems)
        print(f"{'FAIL' if problems else 'ok  '} {script['name']} ({driver})")
        for problem in problems:
            print(f"     {problem[:600]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
