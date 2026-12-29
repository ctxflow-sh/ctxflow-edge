"""Run scenarios: stub the model, run the app against the core, check the core read API."""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import quote

from ctxflow_e2e.core import ApiError, Reader, Stack
from ctxflow_e2e.jsonutil import JsonObject, JsonValue, arr, integer, obj, parse, text
from ctxflow_e2e.stub import StubServer

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "e2e" / "scenarios"
PACKS = ROOT / "e2e" / ".state" / "packs"
APP_TIMEOUT_S = 300
READ_TIMEOUT_S = 60
OUTPUT_TAIL = 3000


@dataclass(frozen=True)
class Scenario:
    """A scenario folder: how to run the app, what the stub answers, what the core must show."""

    name: str
    directory: Path
    command: list[str]
    env: dict[str, str]
    stub: JsonObject
    expect: JsonObject
    setup: list[list[str]] = field(default_factory=list)


def _strings(value: object, what: str) -> list[str]:
    """A JSON array of strings."""
    return [text(v, what) for v in arr(value, what)]


def load(name: str) -> Scenario:
    """Read `e2e/scenarios/<name>/scenario.json` and `expect.json`."""
    directory = SCENARIOS / name
    spec = obj(parse((directory / "scenario.json").read_text()), "scenario.json")
    expect = obj(parse((directory / "expect.json").read_text()), "expect.json")
    validate_expect(name, expect)
    return Scenario(
        name=name,
        directory=directory,
        command=_strings(spec["command"], "command"),
        env={k: text(v, k) for k, v in obj(spec.get("env", {}), "env").items()},
        stub=obj(spec.get("stub", {}), "stub"),
        expect=expect,
        setup=[_strings(c, "setup") for c in arr(spec.get("setup", []), "setup")],
    )


def names() -> list[str]:
    """Every scenario folder."""
    return sorted(p.parent.name for p in SCENARIOS.glob("*/scenario.json"))


def pack_js() -> dict[str, str]:
    """Pack the local JS SDK (`{semconv_tgz}`, `{otel_tgz}`): the dev versions are not on npm."""
    PACKS.mkdir(parents=True, exist_ok=True)
    for old in PACKS.glob("*.tgz"):
        old.unlink()
    subprocess.run(["npm", "run", "build", "--workspaces", "--if-present"], cwd=ROOT, check=True)
    subprocess.run(
        ["npm", "pack", "--workspace", "@ctxflow/semconv", "--workspace", "@ctxflow/otel"]
        + ["--pack-destination", str(PACKS)],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    return {
        "semconv_tgz": str(next(PACKS.glob("ctxflow-semconv-*.tgz"))),
        "otel_tgz": str(next(PACKS.glob("ctxflow-otel-*.tgz"))),
    }


def app_env(stack: Stack, scenario: Scenario, stub: StubServer, run_id: str) -> dict[str, str]:
    """The environment of the app: model base URL, exporter, identity of the run."""
    env = {
        k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "CTXFLOW_CORE_E2E_IMAGE")
    }
    env.update(
        {
            "OPENAI_BASE_URL": stub.base_url("openai"),
            "OPENAI_API_KEY": "stub",
            "OTEL_EXPORTER_OTLP_ENDPOINT": stack.ingest_endpoint,
            "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer%20{quote(stack.ingest_key)}",
            "CTXFLOW_API_KEY": stack.ingest_key,
            "OTEL_SERVICE_NAME": f"e2e-{scenario.name}",
            "CTXFLOW_E2E_CONVERSATION": conversation_key(scenario, run_id),
            "CTXFLOW_E2E_USER": user_id(run_id),
            "CTXFLOW_E2E_RUN": run_id,
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
    )
    env.update(scenario.env)
    return env


def conversation_key(scenario: Scenario, run_id: str) -> str:
    """The conversation key of this run of the scenario (unique per run)."""
    return f"e2e-{scenario.name}-{run_id}"


def user_id(run_id: str) -> str:
    """The end user of this run."""
    return f"e2e-user-{run_id}"


def check(reader: Reader, scenario: Scenario, run_id: str, since: datetime) -> list[str]:
    """The failed checks (`what: expected X, got Y`) of the scenario; empty when it passed.

    `conversations` (with `turns`, `tools`...) checks the conversation read model; `ingestion`
    checks the sources and the index. A scenario holds either or both.
    """
    until = datetime.now(UTC) + timedelta(minutes=5)
    failures: list[str] = []
    if "conversations" in scenario.expect:
        failures += check_conversation(reader, scenario, run_id, since, until)
    if "ingestion" in scenario.expect:
        failures += check_ingestion(reader, scenario, run_id, since, until)
    return failures


TOP_KEYS = frozenset(
    {
        "conversations",
        "turns",
        "model",
        "tokensIn",
        "tokensOut",
        "status",
        "agent",
        "question",
        "answer",
        "tools",
        "retrievalItems",
        "ingestion",
    }
)
INGESTION_KEYS = frozenset({"sources", "deletedStillIndexed"})
SOURCE_KEYS = frozenset({"id", "liveChunks", "op", "indexUpToDate"})


def validate_expect(name: str, expect: JsonObject) -> None:
    """Stop before the app runs when `expect.json` is malformed (a typo would check nothing)."""
    problems: list[str] = []

    def keys(
        data: JsonObject, allowed: frozenset[str], required: frozenset[str], where: str
    ) -> None:
        problems.extend(f"{where}: unknown key {k!r}" for k in sorted(set(data) - allowed))
        problems.extend(f"{where}: missing key {k!r}" for k in sorted(required - set(data)))

    keys(expect, TOP_KEYS, frozenset(), "expect.json")
    if "conversations" not in expect and "ingestion" not in expect:
        problems.append("expect.json: it checks nothing, it needs `conversations` or `ingestion`")
    if "conversations" in expect:
        keys(expect, TOP_KEYS, frozenset({"turns", "tools"}), "expect.json (with conversations)")
    if "ingestion" in expect:
        ingestion = obj(expect["ingestion"], "ingestion")
        keys(ingestion, INGESTION_KEYS, frozenset(), "ingestion")
        for entry in arr(ingestion.get("sources", []), "ingestion.sources"):
            keys(obj(entry, "source"), SOURCE_KEYS, frozenset({"id"}), "ingestion.sources")
    if problems:
        raise SystemExit(f"{name}: " + "; ".join(problems))


def compare(failures: list[str], what: str, expected: object, actual: object) -> None:
    """Add `what` to `failures` when the values differ."""
    if expected != actual:
        failures.append(f"{what}: expected {expected!r}, got {actual!r}")


def check_ingestion(
    reader: Reader, scenario: Scenario, run_id: str, since: datetime, until: datetime
) -> list[str]:
    """The `ingestion` expectation against the sources view of the core.

    `ingestion.sources` lists the sources of this run (`{run}` in an id is the run id) with the
    `liveChunks` they must have in the index and, optionally, their `op` (`insert`, `update`,
    `delete`) and `indexUpToDate`. `ingestion.deletedStillIndexed` is the number of sources of this
    run that were deleted and still have live chunks. Sources of other runs are ignored.
    """
    expect = obj(scenario.expect["ingestion"], "ingestion")
    failures: list[str] = []
    rows = {
        text(r["sourceId"]): r
        for r in reader.sources(_stamp(since), _stamp(until))
        if run_id in text(r["sourceId"])
    }
    for entry in arr(expect.get("sources", []), "ingestion.sources"):
        want = obj(entry, "source")
        source_id = text(want["id"], "source id").replace("{run}", run_id)
        row = rows.get(source_id)
        if row is None:
            failures.append(f"source {source_id}: expected in the sources view, not found")
            continue
        if "liveChunks" in want:
            compare(
                failures,
                f"{source_id} live chunks",
                want["liveChunks"],
                figure(row["liveChunks"]),
            )
        if "op" in want:
            compare(failures, f"{source_id} op", want["op"], row.get("op"))
        if "indexUpToDate" in want:
            compare(
                failures,
                f"{source_id} index up to date",
                want["indexUpToDate"],
                figure(row["indexUpToDate"]),
            )
    if "deletedStillIndexed" in expect:
        stuck = [sid for sid, r in rows.items() if figure(r["deletedStillIndexed"]) is True]
        compare(
            failures, "sources deleted but still indexed", expect["deletedStillIndexed"], len(stuck)
        )
    return failures


def figure(value: JsonValue) -> JsonValue:
    """The value of an `available` or `partial` figure of the data views; `unavailable` as is."""
    data = obj(value, "figure")
    return data.get("value") if data.get("status") in ("available", "partial") else data


def _stamp(moment: datetime) -> str:
    """A moment as the ISO 8601 text the read API takes."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def check_conversation(
    reader: Reader, scenario: Scenario, run_id: str, since: datetime, until: datetime
) -> list[str]:
    """The conversation, turn, tool and retrieval expectations of the scenario."""
    key = conversation_key(scenario, run_id)
    found = [c for c in reader.conversations(_stamp(since), _stamp(until)) if c.get("key") == key]
    expect = scenario.expect
    failures: list[str] = []

    check_equal = partial(compare, failures)

    check_equal("conversations with the run key", expect["conversations"], len(found))
    if len(found) != 1:
        return failures
    conversation = found[0]
    ref = text(conversation["ref"], "ref")
    check_equal("end user", user_id(run_id), conversation.get("principalRef"))
    if "agent" in expect:
        agent = conversation.get("agent")
        check_equal(
            "agent", expect["agent"], agent.get("name") if isinstance(agent, dict) else agent
        )
    turns = [obj(t) for t in arr(reader.get(f"/conversations/{ref}/turns")["items"])]
    check_equal("turns", expect["turns"], len(turns))
    if not turns:
        return failures
    if len(turns) > 1:
        failures.append(
            f"{len(turns)} turns: the checks below read only the first turn, "
            "a scenario with several turns needs a per-turn expectation"
        )
    turn_ref = text(turns[0]["ref"], "turn ref")
    turn = reader.get(f"/turns/{turn_ref}")
    for field_name in ("model", "tokensIn", "tokensOut", "status"):
        if field_name in expect:
            check_equal(field_name, expect[field_name], turn.get(field_name))
    failures += check_turn_text(reader, turn_ref, expect)
    calls = [obj(c) for c in arr(turn["toolCalls"])]
    tools = [
        {"name": c.get("toolName"), "status": c.get("status")}
        for c in calls
        if c.get("kind") == "tool"
    ]
    check_equal(
        "tools", sorted(tool_key(t) for t in arr(expect["tools"])), sorted(map(tool_key, tools))
    )
    items = sum(len(arr(c.get("contextItems", []))) for c in calls)
    if "retrievalItems" in expect:
        check_equal("retrieval items", integer(expect["retrievalItems"]), items)
    return failures


def check_turn_text(reader: Reader, turn_ref: str, expect: JsonObject) -> list[str]:
    """The `question` and `answer` expectations against the text of the turn."""
    wanted = {"question": "prompt", "answer": "answer"}
    if not wanted.keys() & expect.keys():
        return []
    body = reader.get(f"/turns/{turn_ref}/text")
    failures: list[str] = []
    for key, side in wanted.items():
        if key in expect:
            part = body.get(side)
            actual = part.get("text") if isinstance(part, dict) else part
            compare(failures, key, expect[key], actual)
    return failures


def tool_key(tool: object) -> str:
    """A tool call as a sortable string, so the tools compare without their order."""
    return json.dumps(tool, sort_keys=True)


def run(stack: Stack, scenario: Scenario, run_id: str, packs: dict[str, str]) -> bool:
    """Run one scenario; print PASS or the failed checks. Returns whether it passed."""
    for command in scenario.setup:
        subprocess.run(
            [part.format(**packs) for part in command], cwd=scenario.directory, check=True
        )
    since = datetime.now(UTC) - timedelta(minutes=1)
    with StubServer(scenario.stub) as stub:
        try:
            done = subprocess.run(
                scenario.command,
                cwd=scenario.directory,
                env=app_env(stack, scenario, stub, run_id),
                capture_output=True,
                text=True,
                timeout=APP_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            partial = (exc.stdout or b"") + (exc.stderr or b"")
            output = partial if isinstance(partial, str) else partial.decode(errors="replace")
            print(f"FAIL {scenario.name}: the app did not finish in {APP_TIMEOUT_S} s")
            print(output[-OUTPUT_TAIL:])
            return False
        calls = list(stub.requests)
    if done.returncode != 0:
        print(f"FAIL {scenario.name}: the app exited with code {done.returncode}")
        print((done.stdout + done.stderr)[-OUTPUT_TAIL:])
        return False
    reader = Reader(stack)
    deadline = time.monotonic() + READ_TIMEOUT_S
    while True:
        try:
            failures = check(reader, scenario, run_id, since)
        except (ApiError, KeyError, TypeError) as exc:
            failures = [f"the core did not answer as expected ({exc})"]
        if not failures or time.monotonic() > deadline:
            break
        time.sleep(2)
    if failures:
        print(f"FAIL {scenario.name}:")
        print("\n".join(f"  {f}" for f in failures))
        print(f"  model stub requests: {len(calls)}")
        print((done.stdout + done.stderr)[-OUTPUT_TAIL:])
        return False
    print(f"PASS {scenario.name}")
    return True
