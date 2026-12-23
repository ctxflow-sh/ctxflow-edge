"""Python conformance driver: plays one scenario with `ctxflow_otel.init()` and the OTel API.

Usage: `python run.py <scenario.json>`. The harness sets the environment (the scenario `env` and
`OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
section 7.
"""

import asyncio
import json
import logging
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, cast

from ctxflow_otel import (
    Artifact,
    PlainValue,
    agent_turn,
    artifact,
    conversation,
    current_trace_id,
    data_write_span,
    init,
    pipeline,
    record_evaluation,
    score,
    selection,
    step,
    tool,
)
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Tracer
from opentelemetry.util.types import AttributeValue

Step = dict[str, Any]

_OI_KIND = "openinference.span.kind"
# Spans start at least 2 ms apart, so the order of their start times survives a 1 ms clock.
_CLOCK_STEP_S = 0.002
# How long the stub refuses connections, and how long the driver waits for it to listen again.
_REFUSED_MS = 1500
_REFUSED_WAIT_S = 2.0
# `score` sends in the background: time for its warnings (one retry after at most 1 s) to be
# logged before the next score starts.
_SETTLE_S = 1.5

# The trace id the last `current_trace_id` step with a trace kept.
_previous_trace: list[str] = []


async def _run_steps(tracer: Tracer, steps: list[Step]) -> None:
    for spec in steps:
        await _run_step(tracer, spec)


def _retrieval_attributes(step: Step) -> dict[str, AttributeValue]:
    attrs: dict[str, AttributeValue] = {_OI_KIND: "RETRIEVER"}
    if "query" in step:
        attrs["input.value"] = step["query"]
    for i, doc in enumerate(step["documents"]):
        prefix = f"retrieval.documents.{i}.document"
        attrs[f"{prefix}.id"] = doc["id"]
        attrs[f"{prefix}.content"] = doc["text"]
        if "score" in doc:
            attrs[f"{prefix}.score"] = doc["score"]
    return attrs


def _llm_attributes(step: Step) -> dict[str, AttributeValue]:
    attrs: dict[str, AttributeValue] = {
        _OI_KIND: "LLM",
        "llm.output_messages.0.message.role": "assistant",
        "llm.output_messages.0.message.content": step["output"],
    }
    if "model" in step:
        attrs["llm.model_name"] = step["model"]
    if "prompt" in step:
        attrs["input.value"] = step["prompt"]
    return attrs


def _fields(raw: object) -> dict[str, object]:
    """The entries of a JSON object, or an error."""
    if not isinstance(raw, dict):
        raise ValueError(f"expected a JSON object, got {raw!r}")
    return {str(k): v for k, v in raw.items()}


def _text(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"expected text, got {raw!r}")
    return raw


def _value(raw: object) -> PlainValue | Artifact:
    """A value of a scenario as the SDK takes it: bytes and artifacts are wrapped in the file."""
    if isinstance(raw, str) or (isinstance(raw, int) and not isinstance(raw, bool)):
        return raw
    fields = _fields(raw)
    if "bytes_hex" in fields:
        return bytes.fromhex(_text(fields["bytes_hex"]))
    made = _fields(fields["artifact"])
    id_ = made["id"]
    if not isinstance(id_, (str, int)):
        raise ValueError(f"artifact id must be text or an integer, got {id_!r}")
    hash_ = made.get("hash")
    return artifact(_text(made["kind"]), id_, None if hash_ is None else _text(hash_))


class ScenarioError(Exception):
    """The error a `pipeline` step throws inside the block, for the driver to swallow."""


def _fail_with(spec: Step) -> None:
    """Raise the `error` of a step, if it has one."""
    if "error" in spec:
        raise ScenarioError(spec["error"])


async def _play_pipeline(tracer: Tracer, running: pipeline, spec: Step) -> None:
    """The children, then the outputs, then the error of a `pipeline`."""
    await _run_steps(tracer, spec.get("steps", []))
    for output in spec.get("outputs", []):
        derived = output.get("derived_from")
        running.output(
            _value(output["value"]), None if derived is None else [_value(v) for v in derived]
        )
    _fail_with(spec)


async def _run_pipeline(tracer: Tracer, spec: Step) -> None:
    """A `pipeline` step (a step span when the spec has `step`), or a `step` op."""
    inputs = [_value(v) for v in spec.get("inputs", [])]
    await asyncio.sleep(_CLOCK_STEP_S)

    def start() -> pipeline:
        if spec["op"] == "step":
            return step(
                spec["name"],
                inputs,
                attempt=spec.get("attempt"),
                propagate=spec.get("propagate", False),
            )
        return pipeline(
            spec["id"],
            spec.get("name"),
            spec.get("parent"),
            step=spec.get("step"),
            inputs=inputs,
            attempt=spec.get("attempt"),
            propagate=spec.get("propagate", False),
        )

    try:
        if spec.get("async"):
            async with start() as running:
                await asyncio.sleep(_CLOCK_STEP_S)
                await _play_pipeline(tracer, running, spec)
        else:
            with start() as running:
                await _play_pipeline(tracer, running, spec)
    except ScenarioError:
        pass  # the span ended with the error; the scenario goes on


async def _run_turn(tracer: Tracer, spec: Step, turn: agent_turn | conversation) -> None:
    """The body of an `agent_turn` step or of a `conversation` with a turn: input, child steps,
    output, and the error if any."""
    if "input" in spec:
        turn.set_input(_text(spec["input"]))
    await _run_steps(tracer, spec["steps"])
    if "output" in spec:
        turn.set_output(_text(spec["output"]))
    _fail_with(spec)


async def _run_tool_body(tracer: Tracer, spec: Step) -> None:
    """The body of a `tool` step: the child steps, then the error if any."""
    await _run_steps(tracer, spec.get("steps", []))
    _fail_with(spec)


def _read_trace_id(spec: Step) -> None:
    """A `current_trace_id` step: check there is one or none, and keep it."""
    found = current_trace_id()
    if (found is None) != (spec["expect"] == "none"):
        raise AssertionError(f"current_trace_id() is {found!r}, expected {spec['expect']}")
    if found is not None:
        _previous_trace[:] = [found]


class _Log(logging.Handler):
    """Writes the log to standard error, the warnings of the SDK marked for the harness."""

    def emit(self, record: logging.LogRecord) -> None:
        """One line per record."""
        text = self.format(record)
        sdk = record.name.startswith("ctxflow") and record.levelno >= logging.WARNING
        sys.stderr.write(f"@warning {json.dumps(text)}\n" if sdk else f"{text}\n")
        sys.stderr.flush()


_log = _Log()


def _mark_score(name: str) -> None:
    """Start reporting the log (once) and say which score comes next."""
    if _log not in logging.getLogger().handlers:
        logging.getLogger().addHandler(_log)
    sys.stderr.write(f"@score {name}\n")
    sys.stderr.flush()


async def _score(spec: Step) -> None:
    """A `score` step: `score()` with the options of the step only."""
    previous = spec.get("trace") == "previous"
    trace_id = _previous_trace[0] if previous else current_trace_id()
    if trace_id is None:
        raise AssertionError("no trace id to score")
    options: dict[str, Any] = {
        k: spec[k] for k in ("item_ref", "comment", "source", "author") if k in spec
    }
    if spec.get("current_span"):
        options["span_id"] = format(trace.get_current_span().get_span_context().span_id, "016x")
    _mark_score(spec["name"])
    score(trace_id, spec["name"], spec["value"], **options)
    if not previous:  # the last one is left to the interpreter to wait for
        await asyncio.sleep(_SETTLE_S)


async def _run_refused(tracer: Tracer, spec: Step) -> None:
    """A `refused` step: the child steps while the stub refuses connections."""
    url = f"{os.environ['OTEL_EXPORTER_OTLP_ENDPOINT']}/_stub/refuse"
    request = urllib.request.Request(url, json.dumps({"ms": _REFUSED_MS}).encode())
    with urllib.request.urlopen(request):
        pass
    await _run_steps(tracer, spec["steps"])
    await asyncio.sleep(_REFUSED_WAIT_S)


def _selection_item(raw: object) -> object:
    """An item of a `selection` step: with `pair`, the tuple of the item and that number."""
    item = _fields(raw)
    if "pair" not in item:
        return item
    score = item.pop("pair")
    return (item, score)


def _run_selection(spec: Step) -> None:
    """A `selection` step: the wrapped function, or with `block` the context manager."""
    items = [_selection_item(raw) for raw in cast(list[object], spec["items"])]
    kept = [items[k] if isinstance(k, int) else k for k in cast(list[int | str], spec["keep"])]
    options = {"reason": spec.get("reason"), "source": spec.get("source")}
    try:
        if spec.get("block"):
            with selection(spec["name"], items=items, **options) as running:
                running.keep(kept)
                _fail_with(spec)
        else:

            @selection(spec["name"], **options)
            def select(received: list[object]) -> list[object]:
                _fail_with(spec)
                return kept

            select(items)
    except ScenarioError:
        pass  # the step ended with the error; the scenario goes on


async def _run_step(tracer: Tracer, step: Step) -> None:
    op = step["op"]
    if op == "conversation":
        await asyncio.sleep(_CLOCK_STEP_S)
        try:
            with conversation(
                step["id"],
                step.get("end_user_id"),
                step.get("title"),
                turn=step.get("turn"),
                propagate=step.get("propagate", False),
            ) as running:
                await _run_turn(tracer, step, running)
        except ScenarioError:
            pass  # the block ended with the error; the scenario goes on
        return
    if op in ("pipeline", "step"):
        await _run_pipeline(tracer, step)
        return
    if op == "agent_turn":
        await asyncio.sleep(_CLOCK_STEP_S)
        try:
            if step.get("async"):
                async with agent_turn(_text(step["agent"])) as turn:
                    await _run_turn(tracer, step, turn)
            else:
                with agent_turn(_text(step["agent"])) as turn:
                    await _run_turn(tracer, step, turn)
        except ScenarioError:
            pass  # the turn ended with the error; the scenario goes on
        return
    if op == "tool":
        await asyncio.sleep(_CLOCK_STEP_S)
        try:
            if step.get("async"):
                async with tool(step["name"], step.get("call_id")):
                    await _run_tool_body(tracer, step)
            else:
                with tool(step["name"], step.get("call_id")):
                    await _run_tool_body(tracer, step)
        except ScenarioError:
            pass  # the tool ended with the error; the scenario goes on
        return
    if op == "data_write":
        await asyncio.sleep(_CLOCK_STEP_S)
        with data_write_span(step["source"], step["ids"]):
            await _run_steps(tracer, step.get("steps", []))
        return
    if op == "current_trace_id":
        _read_trace_id(step)
        return
    if op == "score":
        await _score(step)
        return
    if op == "record_evaluation":
        record_evaluation(step["name"], step["value"], step.get("explanation"))
        return
    if op == "refused":
        await _run_refused(tracer, step)
        return
    if op == "selection":
        await asyncio.sleep(_CLOCK_STEP_S)
        _run_selection(step)
        return
    attributes: dict[str, AttributeValue]
    if op == "span":
        attributes = cast(dict[str, AttributeValue], step.get("attributes", {}))
    elif op == "retrieval":
        attributes = _retrieval_attributes(step)
    elif op == "llm":
        attributes = _llm_attributes(step)
    else:
        raise ValueError(f"unknown step {op!r}")
    default_name = {"retrieval": "retrieve", "llm": "generate"}.get(op, "")
    await asyncio.sleep(_CLOCK_STEP_S)
    with tracer.start_as_current_span(step.get("name", default_name), attributes=attributes):
        await _run_steps(tracer, step.get("steps", []))


def main(argv: list[str]) -> int:
    """Play the scenario at `argv[1]`, flush and shut the provider down."""
    scenario = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    provider = init()
    assert isinstance(provider, TracerProvider)
    asyncio.run(_run_steps(trace.get_tracer("ctxflow-conformance"), scenario["steps"]))
    provider.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
