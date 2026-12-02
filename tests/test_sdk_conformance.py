"""SDK conformance vectors (ctxflow-semconv): config, identity, record reads and operations.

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
    conversation,
    data_operation,
    data_read,
    data_write,
    data_write_span,
    declare_data_operation,
    declare_data_read,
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
