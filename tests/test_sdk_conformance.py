"""SDK conformance vectors (ctxflow-semconv): config, identity, record reads, operations and steps.

Tier 1: the vectors are language-neutral and generated from this SDK (`make gen`); the other SDKs
read the same files. Identity cases run through the real `IdentityProcessor` on a real span.
"""

import importlib
import json
import logging
from typing import Any

import pytest
from ctxflow_otel import (
    Config,
    IdentityProcessor,
    artifact,
    conversation,
    data_operation,
    data_read,
    data_write,
    data_write_span,
    declare_data_operation,
    declare_data_read,
    pipeline,
    plain_value_id,
    step,
    step_attributes,
)
from ctxflow_otel.distro import _ENV_DEFAULTS
from ctxflow_semconv import conformance_vectors
from opentelemetry import baggage, context, trace
from opentelemetry.sdk.trace import TracerProvider

Case = dict[str, Any]


def _load(name: str) -> dict[str, Any]:
    data = json.loads(conformance_vectors(name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


CONFIG = _load("config.json")
IDENTITY = _load("identity.json")
DATA_READ = _load("data-read.json")
DATA_WRITE = _load("data-write.json")
DATA_OPERATION = _load("data-operation.json")
PLAIN_VALUE = _load("plain-value.json")
STEP = _load("step.json")


@pytest.mark.parametrize("case", CONFIG["cases"], ids=lambda c: c["name"])
def test_config_from_env(case: Case) -> None:
    """`Config.from_env` gives the vector's config, or fails naming the invalid variable."""
    expected = case["expected"]
    if "error" in expected:
        with pytest.raises(ValueError, match=f"{expected['error']}="):
            Config.from_env(case["env"])
        return
    config = Config.from_env(case["env"])
    assert {
        "deterministic_ids": config.deterministic_ids,
    } == expected["config"]


def test_otel_env_defaults() -> None:
    """The exporter defaults of the vectors are the ones the SDK applies."""
    assert CONFIG["otel_env_defaults"] == _ENV_DEFAULTS


@pytest.mark.parametrize("case", IDENTITY["cases"], ids=lambda c: c["name"])
def test_identity_from_baggage(case: Case, caplog: pytest.LogCaptureFixture) -> None:
    """A span started under this baggage gets the vector's attributes and warnings."""
    provider = TracerProvider()
    provider.add_span_processor(IdentityProcessor())
    ctx = context.get_current()
    for key, value in case["baggage"].items():
        ctx = baggage.set_baggage(key, value, ctx)
    token = context.attach(ctx)
    try:
        with caplog.at_level(logging.WARNING, logger="ctxflow_otel.identity"):
            span = provider.get_tracer("conformance").start_span("probe")
    finally:
        context.detach(token)
    expected = case["expected"]
    assert dict(getattr(span, "attributes", None) or {}) == expected["attributes"]
    warned = sorted(str(r.args[0]) for r in caplog.records if isinstance(r.args, tuple))
    assert warned == expected["warnings"]


@pytest.mark.parametrize("case", IDENTITY["conversation"], ids=lambda c: c["name"])
def test_conversation_baggage(case: Case) -> None:
    """`conversation()` sets the vector's baggage, or rejects the invalid argument."""
    expected = case["expected"]
    if "error" in expected:
        with pytest.raises(ValueError, match=expected["error"]):
            conversation(**case["args"])
        return
    with conversation(**case["args"]):
        assert {k: str(v) for k, v in baggage.get_all().items()} == expected["baggage"]


@pytest.mark.parametrize("case", DATA_READ["cases"], ids=lambda c: c["name"])
def test_data_read(case: Case) -> None:
    """`data_read` gives the vector's attributes; the wrapper writes the same ones on the span."""
    assert data_read(**case["args"]) == case["expected"]
    provider = TracerProvider()
    with provider.get_tracer("conformance").start_as_current_span("tool") as span:
        declare_data_read(**case["args"])
    assert dict(getattr(span, "attributes", None) or {}) == {
        k: tuple(v) if isinstance(v, list) else v for k, v in case["expected"].items()
    }


def test_declare_data_read_warns_once_when_the_span_ended(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two calls on an ended span write nothing and log one warning."""
    # `ctxflow_otel.data_read` the attribute is the function, so load the module by name.
    monkeypatch.setattr(importlib.import_module("ctxflow_otel.data_read"), "_warned", set())
    provider = TracerProvider()
    with (
        caplog.at_level(logging.WARNING, logger="ctxflow_otel.data_read"),
        provider.get_tracer("conformance").start_as_current_span("tool") as span,
    ):
        span.end()
        declare_data_read("sql", "client.customers", ["1"])
        declare_data_read("sql", "client.customers", ["2"])
    messages = [r.getMessage() for r in caplog.records if r.name == "ctxflow_otel.data_read"]
    assert len(messages) == 1
    assert "declare_data_read wrote nothing because the active span is not recording" in messages[0]


@pytest.mark.parametrize("case", DATA_WRITE["cases"], ids=lambda c: c["name"])
def test_data_write(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """`data_write` gives the vector's attributes; the span helper writes them on a `data.write`."""
    assert data_write(**case["args"]) == case["expected"]
    provider = TracerProvider()
    monkeypatch.setattr(trace, "get_tracer", lambda name, *_: provider.get_tracer(name))
    with data_write_span(**case["args"]) as span:
        pass
    assert getattr(span, "name", None) == "data.write"
    assert dict(getattr(span, "attributes", None) or {}) == {
        k: tuple(v) if isinstance(v, list) else v for k, v in case["expected"].items()
    }


@pytest.mark.parametrize("case", DATA_OPERATION["cases"], ids=lambda c: c["name"])
def test_data_operation(case: Case) -> None:
    """`data_operation` gives the vector's attributes; the wrapper writes them on the span."""
    operation = case["args"]["operation"]
    assert data_operation(operation) == case["expected"]
    provider = TracerProvider()
    with provider.get_tracer("conformance").start_as_current_span("call") as span:
        declare_data_operation(operation)
    assert dict(getattr(span, "attributes", None) or {}) == case["expected"]


@pytest.mark.parametrize("case", IDENTITY["pipeline"], ids=lambda c: c["name"])
def test_pipeline_baggage(case: Case) -> None:
    """`pipeline()` sets the vector's baggage over the one around it, or rejects an argument."""
    ctx = context.get_current()
    for key, value in case["baggage"].items():
        ctx = baggage.set_baggage(key, value, ctx)
    token = context.attach(ctx)
    try:
        expected = case["expected"]
        if "error" in expected:
            with pytest.raises(ValueError, match=expected["error"]):
                pipeline(**case["args"])
            return
        with pipeline(**case["args"]):
            assert {k: str(v) for k, v in baggage.get_all().items()} == expected["baggage"]
    finally:
        context.detach(token)


def _value(raw: Any) -> Any:
    """A value of a vector as the SDK takes it: bytes and artifacts are wrapped in the file."""
    if isinstance(raw, dict) and set(raw) == {"bytes_hex"}:
        return bytes.fromhex(raw["bytes_hex"])
    if isinstance(raw, dict) and set(raw) == {"artifact"}:
        return artifact(**raw["artifact"])
    return raw


@pytest.mark.parametrize("case", PLAIN_VALUE["cases"], ids=lambda c: c["name"])
def test_plain_value_id(case: Case) -> None:
    """`plain_value_id` gives the vector's id and basis, or rejects the value."""
    expected = case["expected"]
    if "error" in expected:
        with pytest.raises((ValueError, TypeError), match=expected["error"]):
            plain_value_id(_value(case["value"]))
        return
    assert plain_value_id(_value(case["value"])) == (expected["id"], expected["basis"])


@pytest.mark.parametrize("case", PLAIN_VALUE["artifact"], ids=lambda c: c["name"])
def test_artifact(case: Case) -> None:
    """`artifact` gives the vector's artifact, or rejects the invalid argument."""
    expected = case["expected"]
    if "error" in expected:
        with pytest.raises((ValueError, TypeError), match=expected["error"]):
            artifact(**case["args"])
        return
    made = artifact(**case["args"])
    assert {"kind": made.kind, "id": made.id, "hash": made.hash} == expected


def _step_arguments(args: Case) -> tuple[list[Any], list[tuple[Any, list[Any] | None]]]:
    inputs = [_value(v) for v in args["inputs"]] if isinstance(args.get("inputs"), list) else []
    outputs = [
        (
            _value(o["value"]),
            None if "derived_from" not in o else [_value(v) for v in o["derived_from"]],
        )
        for o in args.get("outputs", [])
    ]
    return inputs, outputs


@pytest.mark.parametrize("case", STEP["cases"], ids=lambda c: c["name"])
def test_step_attributes(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """`step_attributes` gives the vector's attributes; `step()` writes them on its span."""
    args = case["args"]
    expected = case["expected"]
    inputs, outputs = _step_arguments(args)
    options = {k: args[k] for k in ("attempt", "max_items") if k in args}
    if "error" in expected:
        with pytest.raises((ValueError, TypeError), match=expected["error"]):
            step_attributes(
                args["name"],
                args["inputs"] if isinstance(args.get("inputs"), str) else inputs,
                outputs,
                **options,
            )
        return
    assert step_attributes(args["name"], inputs, outputs, **options) == expected["attributes"]
    if "max_items" in args:
        return  # `step()` always uses the default limit
    provider = TracerProvider()
    monkeypatch.setattr(trace, "get_tracer", lambda name, *_: provider.get_tracer(name))
    with step(args["name"], inputs, attempt=args.get("attempt")) as running:
        for value, derived_from in outputs:
            running.output(value, derived_from)
    span = running.span
    assert getattr(span, "name", None) == f"step {args['name']}"
    assert dict(getattr(span, "attributes", None) or {}) == {
        k: tuple(v) if isinstance(v, list) else v for k, v in expected["attributes"].items()
    }
