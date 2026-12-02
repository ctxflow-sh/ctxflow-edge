"""Python conformance driver: plays one scenario with `ctxflow_otel.init()` and the OTel API.

Usage: `python run.py <scenario.json>`. The harness sets the environment (the scenario `env` and
`OTEL_EXPORTER_OTLP_ENDPOINT`); this script only reads the scenario. See `docs/sdk-spec.md`,
section 7.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any, cast

from ctxflow_otel import conversation, init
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
