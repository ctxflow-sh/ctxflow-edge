"""Python driver of the `prompt()` conformance: `python prompt_run.py <script.json>`.

The format of the script and of the output is in `conformance/prompt_harness.py`.
"""

import asyncio
import json
import logging
import sys
import time
import urllib.request
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

# The `advance` step: every clock of the standard library is shifted, before the SDK is imported,
# so that the SDK needs no hook for the tests.
_offset = 0.0


def _shift_seconds(clock: Callable[[], float]) -> Callable[[], float]:
    return lambda: clock() + _offset


def _shift_nanoseconds(clock: Callable[[], int]) -> Callable[[], int]:
    return lambda: clock() + int(_offset * 1e9)


time.time = _shift_seconds(time.time)
time.monotonic = _shift_seconds(time.monotonic)
time.perf_counter = _shift_seconds(time.perf_counter)
time.time_ns = _shift_nanoseconds(time.time_ns)
time.monotonic_ns = _shift_nanoseconds(time.monotonic_ns)
time.perf_counter_ns = _shift_nanoseconds(time.perf_counter_ns)

import ctxflow_otel  # noqa: E402
from opentelemetry import baggage, context, propagate, trace  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402

Step = dict[str, Any]

_WAIT_S = 5.0
_SETTLE_S = 0.3


class ApplicationError(Exception):
    """The error of the `raise` step."""


class _Records(logging.Handler):
    """Every log record as text, and the warnings of the SDK apart."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.text: list[str] = []
        self.warnings: list[str] = []
        self.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        line = self.format(record)
        self.text.append(line)
        if record.name.startswith("ctxflow") and record.levelno >= logging.WARNING:
            self.warnings.append(line)


def _clock() -> float:
    return time.monotonic() - _offset


def _error(exc: Exception) -> Step:
    kinds = ((RuntimeError, "unavailable"), (TypeError, "type"), (ValueError, "value"))
    kind = next((name for cls, name in kinds if isinstance(exc, cls)), type(exc).__name__)
    return {"error": kind, "message": str(exc)}


Body = Callable[[], Awaitable[None]]


async def _prompt(
    control: str, step: Step, results: list[Step], inside: Body | None = None
) -> None:
    """A `prompt` step: its result takes its place before the results of its children."""
    result: Step = {}
    results.append(result)
    args = step.get("args") or {k: step[k] for k in ("name", "key", "fallback") if k in step}

    async def body(value: ctxflow_otel.Prompt, started: float) -> None:
        result["ms"] = (_clock() - started) * 1000
        result.update(name=value.name, version=value.version, text=value.text)
        if "render" in step:
            try:
                result["rendered"] = value.render(**step["render"])
            except (TypeError, ValueError) as exc:
                result.update(_error(exc))
        if inside:
            await inside()
        else:
            await _run(control, step.get("steps", []), results)

    started = _clock()
    try:
        if step.get("async"):
            async with ctxflow_otel.prompt(**args) as value:
                await body(value, started)
        else:
            with ctxflow_otel.prompt(**args) as value:
                await body(value, started)
    except ApplicationError:
        result["raised"] = True
    except Exception as exc:  # reported, and judged by the harness
        result.setdefault("ms", (_clock() - started) * 1000)
        result.update(_error(exc))


async def _overlap(control: str, blocks: list[Step], results: list[Step]) -> None:
    """Two sibling blocks open at the same time; the first one runs its steps and ends first."""
    first, second = blocks
    second_open, first_ended = asyncio.Event(), asyncio.Event()

    async def one() -> None:
        await second_open.wait()
        await _run(control, first.get("steps", []), results)

    async def two() -> None:
        second_open.set()
        await first_ended.wait()
        await _run(control, second.get("steps", []), results)

    async def ending(step: Step, inside: Body, ended: asyncio.Event) -> None:
        try:
            await _prompt(control, step, results, inside)
        finally:
            ended.set()

    await asyncio.gather(ending(first, one, first_ended), ending(second, two, second_open))


def _count(control: str) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"{control}/_control/requests", timeout=_WAIT_S) as answer:
        return int(answer.read())


def _until(step: Step) -> Step:
    deadline = _clock() + _WAIT_S
    while True:
        with ctxflow_otel.prompt(step["name"]) as value:
            version = value.version
        if version == step["expect"]["version"] or _clock() > deadline:
            return {"version": version}
        time.sleep(0.05)


# Blocks open by `open`, and contexts kept by `capture`.
_opened: dict[str, AbstractContextManager[ctxflow_otel.Prompt]] = {}
_captured: dict[str, context.Context] = {}
# Work started by `defer`, and what lets it go on.
_deferred: list[asyncio.Task[None]] = []
_resumed = asyncio.Event()


async def _later(gate: asyncio.Event, control: str, steps: list[Step], results: list[Step]) -> None:
    await gate.wait()
    await _run(control, steps, results)


async def _run(control: str, steps: list[Step], results: list[Step]) -> None:
    tracer = trace.get_tracer("ctxflow-conformance")
    for step in steps:
        op = step["op"]
        children = step.get("steps", [])
        if op == "prompt":
            await _prompt(control, step, results)
        elif op == "open":
            manager = ctxflow_otel.prompt(step["name"])
            value = manager.__enter__()
            _opened[step["id"]] = manager
            results.append({"name": value.name, "version": value.version, "text": value.text})
        elif op == "close":
            _opened.pop(step["id"]).__exit__(None, None, None)
        elif op == "capture":
            _captured[step["id"]] = context.get_current()
        elif op == "attach":
            token = context.attach(_captured[step["id"]])
            try:
                await _run(control, children, results)
            finally:
                context.detach(token)
        elif op == "overlap":
            await _overlap(control, step["blocks"], results)
        elif op == "defer":
            # A task copies the context of the point where it is made.
            _deferred.append(asyncio.create_task(_later(_resumed, control, children, results)))
        elif op == "resume":
            _resumed.set()
            await asyncio.gather(*_deferred)
            _deferred.clear()
            _resumed.clear()
        elif op == "advance":
            global _offset
            _offset += step["seconds"]
        elif op == "requests":
            deadline = _clock() + _WAIT_S
            while _count(control) < step["expect"] and _clock() < deadline:
                time.sleep(0.02)
            time.sleep(_SETTLE_S)
            results.append({"count": _count(control)})
        elif op == "until":
            results.append(_until(step))
        elif op == "span":
            with tracer.start_as_current_span(step["name"]):
                await _run(control, children, results)
        elif op == "conversation":
            with ctxflow_otel.conversation(step["id"]):
                await _run(control, children, results)
        elif op == "baggage":
            incoming = context.get_current()
            for key, value in step["entries"].items():
                incoming = baggage.set_baggage(key, value, incoming)
            token = context.attach(incoming)
            try:
                await _run(control, children, results)
            finally:
                context.detach(token)
        elif op == "headers":
            headers: dict[str, str] = {}
            propagate.inject(headers)
            entries = {k: str(v) for k, v in baggage.get_all().items()}
            results.append({"headers": headers, "baggage": entries})
        elif op == "raise":
            raise ApplicationError("the application failed")
        else:
            raise ValueError(f"unknown step {op!r}")


def main(argv: list[str]) -> int:
    """Play the script at `argv[1]` and print what happened."""
    script = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    records = _Records()
    logging.getLogger().addHandler(records)
    logging.getLogger().setLevel(logging.DEBUG)
    provider = ctxflow_otel.init()
    assert isinstance(provider, TracerProvider)
    results: list[Step] = []
    asyncio.run(_run(script["control"], script["steps"], results))
    provider.shutdown()
    output = {"results": results, "warnings": records.warnings, "log": "\n".join(records.text)}
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
