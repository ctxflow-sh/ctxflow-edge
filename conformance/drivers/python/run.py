"""Python conformance driver: plays one scenario with `ctxflow_otel.init()` and the OTel API.

Usage: `python run.py <scenario.json>`. The harness sets the environment (the scenario `env` and
`OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
section 7.
"""

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any, cast

from ctxflow_otel import artifact, conversation, init, pipeline
from ctxflow_otel import step as start_step
from ctxflow_otel.pipeline import Step as RunningStep
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Tracer
from opentelemetry.util.types import AttributeValue

Step = dict[str, Any]

_OI_KIND = "openinference.span.kind"
# Spans start at least 2 ms apart, so the order of their start times survives a 1 ms clock.
_CLOCK_STEP_S = 0.002


def _run_steps(tracer: Tracer, steps: list[Step]) -> None:
    for step in steps:
        _run_step(tracer, step)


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


def _value(raw: Any) -> Any:
    """A value of a scenario as the SDK takes it: bytes and artifacts are wrapped in the file."""
    if isinstance(raw, dict) and "bytes_hex" in raw:
        return bytes.fromhex(raw["bytes_hex"])
    if isinstance(raw, dict) and "artifact" in raw:
        return artifact(**raw["artifact"])
    return raw


class _ScenarioError(Exception):
    """The error a `pipeline_step` throws inside the step, for the driver to swallow."""


def _play_pipeline_step(tracer: Tracer, running: RunningStep, spec: Step) -> None:
    """The children, then the outputs, then the error of a `pipeline_step`."""
    _run_steps(tracer, spec.get("steps", []))
    for output in spec.get("outputs", []):
        derived = output.get("derived_from")
        running.output(
            _value(output["value"]), None if derived is None else [_value(v) for v in derived]
        )
    if "error" in spec:
        raise _ScenarioError(spec["error"])


async def _play_async_step(tracer: Tracer, spec: Step, inputs: list[Any]) -> None:
    async with start_step(spec["name"], inputs, attempt=spec.get("attempt")) as running:
        await asyncio.sleep(_CLOCK_STEP_S)
        _play_pipeline_step(tracer, running, spec)


def _run_pipeline_step(tracer: Tracer, spec: Step) -> None:
    inputs = [_value(v) for v in spec.get("inputs", [])]
    time.sleep(_CLOCK_STEP_S)
    try:
        if spec.get("async"):
            asyncio.run(_play_async_step(tracer, spec, inputs))
        else:
            with start_step(spec["name"], inputs, attempt=spec.get("attempt")) as running:
                _play_pipeline_step(tracer, running, spec)
    except _ScenarioError:
        pass  # the step ended with the error; the scenario goes on


def _run_step(tracer: Tracer, step: Step) -> None:
    op = step["op"]
    if op == "conversation":
        with conversation(
            step["id"],
            step.get("user_id"),
            step.get("session_id"),
            step.get("turn"),
            step.get("title"),
        ):
            _run_steps(tracer, step["steps"])
        return
    if op == "pipeline":
        with pipeline(step["id"], step.get("name"), step.get("parent")):
            _run_steps(tracer, step["steps"])
        return
    if op == "pipeline_step":
        _run_pipeline_step(tracer, step)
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
    time.sleep(_CLOCK_STEP_S)
    with tracer.start_as_current_span(step.get("name", default_name), attributes=attributes):
        _run_steps(tracer, step.get("steps", []))


def main(argv: list[str]) -> int:
    """Play the scenario at `argv[1]`, flush and shut the provider down."""
    scenario = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    provider = init()
    assert isinstance(provider, TracerProvider)
    _run_steps(trace.get_tracer("ctxflow-conformance"), scenario["steps"])
    provider.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
