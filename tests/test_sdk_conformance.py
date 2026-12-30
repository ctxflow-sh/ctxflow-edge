"""SDK conformance vectors (ctxflow-semconv): config, identity, records, steps and source time.

Tier 1: the vectors are language-neutral and generated from this SDK (`make gen`); the other SDKs
read the same files. Identity cases run through the real `IdentityProcessor` on a real span.
"""

import importlib
import json
import logging
from typing import Any, cast

import pytest
from ctxflow_otel import (
    Artifact,
    Config,
    IdentityProcessor,
    PlainValue,
    agent_turn,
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
from ctxflow_otel.ingest import common as ingest_common
from ctxflow_semconv import conformance_vectors
from opentelemetry import baggage, context, trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF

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
SOURCE_MODIFIED_AT = _load("source-modified-at.json")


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


@pytest.mark.parametrize("case", SOURCE_MODIFIED_AT["cases"], ids=lambda c: c["name"])
def test_source_modified_at_attributes(
    case: Case, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1, R2, R4, R5: the vector's attributes, and a warning only for a refused value."""
    monkeypatch.setattr(ingest_common, "_warned", set())
    with caplog.at_level(logging.WARNING, logger=ingest_common.__name__):
        attributes = ingest_common.source_modified_at_attributes(case["value"])
    expected = case["expected"]
    assert attributes == expected["attributes"]
    warned = [r for r in caplog.records if r.name == ingest_common.__name__]
    assert len(warned) == (1 if expected["warns"] else 0)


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


def _fields(raw: object) -> dict[str, object]:
    """The entries of a JSON object, or an error."""
    if not isinstance(raw, dict):
        raise ValueError(f"expected a JSON object, got {raw!r}")
    return {str(k): v for k, v in raw.items()}


def _value_artifact(raw: object) -> Artifact:
    """An artifact of a vector: `{kind, id, hash?}`."""
    fields = _fields(raw)
    # A kind, id or hash of the wrong type is a deliberate case: `artifact()` must reject it.
    return artifact(
        cast("str", fields["kind"]),
        cast("str | int", fields["id"]),
        cast("str | None", fields.get("hash")),
    )


def _value(raw: object) -> PlainValue | Artifact:
    """A value of a vector as the SDK takes it: bytes and artifacts are wrapped in the file."""
    if isinstance(raw, dict):
        fields = _fields(raw)
        if set(fields) == {"bytes_hex"}:
            hex_ = fields["bytes_hex"]
            if not isinstance(hex_, str):
                raise ValueError("bytes_hex must be text")
            return bytes.fromhex(hex_)
        if set(fields) == {"artifact"}:
            return _value_artifact(fields["artifact"])
    # Any other JSON value (a boolean, a decimal, null, a list) is a deliberate case: the SDK
    # must reject it, so it goes in as it is.
    return cast("PlainValue | Artifact", raw)


def _value_list(raw: object) -> list[PlainValue | Artifact] | None:
    """A list of values, or `None` when absent."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("expected a list of values")
    return [_value(v) for v in raw]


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
            _value_artifact(case["args"])
        return
    made = _value_artifact(case["args"])
    assert {"kind": made.kind, "id": made.id, "hash": made.hash} == expected


def _step_arguments(
    args: Case,
) -> tuple[
    list[PlainValue | Artifact],
    list[tuple[PlainValue | Artifact, list[PlainValue | Artifact] | None]],
]:
    inputs = [_value(v) for v in args["inputs"]] if isinstance(args.get("inputs"), list) else []
    outputs = [
        (_value(o["value"]), _value_list(o.get("derived_from"))) for o in args.get("outputs", [])
    ]
    return inputs, outputs


@pytest.mark.parametrize("case", STEP["cases"], ids=lambda c: c["name"])
def test_step_attributes(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """`step_attributes` gives the vector's attributes; `pipeline(step=...)` writes them."""
    args = case["args"]
    expected = case["expected"]
    inputs, outputs = _step_arguments(args)
    attempt = args.get("attempt")
    max_items = args.get("max_items")
    if "error" in expected:
        with pytest.raises((ValueError, TypeError), match=expected["error"]):
            step_attributes(
                args["name"],
                args["inputs"] if isinstance(args.get("inputs"), str) else inputs,
                outputs,
                attempt=attempt,
                max_items=max_items,
            )
        return
    assert (
        step_attributes(args["name"], inputs, outputs, attempt=attempt, max_items=max_items)
        == expected["attributes"]
    )
    if "max_items" in args:
        return  # `pipeline(step=...)` always uses the default limit
    provider = TracerProvider()
    monkeypatch.setattr(trace, "get_tracer", lambda name, *_: provider.get_tracer(name))
    with pipeline("run-1", step=args["name"], inputs=inputs, attempt=attempt) as running:
        for value, derived_from in outputs:
            running.output(value, derived_from)
    span = running.span
    assert getattr(span, "name", None) == f"step {args['name']}"
    assert dict(getattr(span, "attributes", None) or {}) == {
        "ctxflow.pipeline.id": "run-1",
        **{k: tuple(v) if isinstance(v, list) else v for k, v in expected["attributes"].items()},
    }


class _Recorder:
    """A provider with the identity processor and an in-memory exporter, as the global tracer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.exporter = InMemorySpanExporter()
        self.provider = TracerProvider()
        self.provider.add_span_processor(IdentityProcessor())
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        monkeypatch.setattr(trace, "get_tracer", lambda name, *_: self.provider.get_tracer(name))

    def spans(self) -> list[ReadableSpan]:
        """The finished spans, in end order."""
        return list(self.exporter.get_finished_spans())


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    """Spans of the SDK wrappers go to an in-memory exporter."""
    return _Recorder(monkeypatch)


def _attr(span: ReadableSpan, key: str) -> object:
    return (span.attributes or {}).get(key)


def test_conversation_opens_no_span_and_two_turns_are_two_traces(recorder: _Recorder) -> None:
    """With no outer span each turn starts its own trace; both carry the conversation id."""
    with conversation("conv-1", end_user_id="u1", title="Hello"):
        with agent_turn("bot"):
            pass
        with agent_turn("bot"):
            pass
    first, second = recorder.spans()
    assert [s.name for s in (first, second)] == ["invoke_agent bot", "invoke_agent bot"]
    assert first.parent is None and second.parent is None
    assert first.context.trace_id != second.context.trace_id
    for span in (first, second):
        assert _attr(span, "ctxflow.conversation.id") == "conv-1"
        assert _attr(span, "ctxflow.end_user.id") == "u1"
        assert _attr(span, "ctxflow.conversation.title") == "Hello"


def test_a_turn_inside_an_outer_span_is_its_child(recorder: _Recorder) -> None:
    """An active span (for example an HTTP request) keeps the turn in its trace."""
    tracer = recorder.provider.get_tracer("app")
    with conversation("conv-1"), tracer.start_as_current_span("request"), agent_turn("bot"):
        pass
    turn, request = recorder.spans()
    assert request.name == "request" and request.parent is None
    assert turn.parent is not None and turn.parent.span_id == request.context.span_id
    assert turn.context.trace_id == request.context.trace_id
    assert _attr(turn, "ctxflow.conversation.id") == "conv-1"


@pytest.mark.parametrize("propagate", [True, False])
def test_conversation_marks_reach_spans_and_the_baggage_only_when_propagated(
    recorder: _Recorder, propagate: bool
) -> None:
    """The marks are on every span of the block; only `propagate=True` puts them in the baggage."""
    with conversation("conv-1", end_user_id="u1", title="Hello", propagate=propagate):
        seen = {k: str(v) for k, v in baggage.get_all().items()}
        with agent_turn("bot"):
            pass
    (turn,) = recorder.spans()
    assert _attr(turn, "ctxflow.conversation.id") == "conv-1"
    assert _attr(turn, "ctxflow.end_user.id") == "u1"
    assert _attr(turn, "ctxflow.conversation.title") == "Hello"
    # The title is never in the baggage, with or without propagation.
    assert seen == (
        {"ctxflow.conversation.id": "conv-1", "ctxflow.end_user.id": "u1"} if propagate else {}
    )


def test_a_local_conversation_does_not_inherit_the_outer_one(recorder: _Recorder) -> None:
    """A default block inside a propagated one: own marks, no key of the outer one."""
    with conversation("outer", end_user_id="u-outer", title="Outer", propagate=True):
        with conversation("inner"), agent_turn("bot"):
            assert baggage.get_all() == {}
        with agent_turn("bot"):
            pass
    inner, outer = recorder.spans()
    assert _attr(inner, "ctxflow.conversation.id") == "inner"
    assert _attr(inner, "ctxflow.end_user.id") is None
    assert _attr(inner, "ctxflow.conversation.title") is None
    assert _attr(outer, "ctxflow.conversation.id") == "outer"
    assert _attr(outer, "ctxflow.end_user.id") == "u-outer"


def test_an_error_in_a_conversation_propagates_unchanged(recorder: _Recorder) -> None:
    """There is no span to mark: the exception passes through."""
    with pytest.raises(RuntimeError, match="boom"), conversation("conv-1"):
        raise RuntimeError("boom")
    assert recorder.spans() == []


@pytest.mark.parametrize("propagate", [True, False])
def test_steps_in_a_pipeline_are_separate_traces_that_share_the_pipeline_id(
    recorder: _Recorder, propagate: bool
) -> None:
    """`pipeline(id)` opens no span; each step is a root span with the pipeline keys."""
    with pipeline("run-1", name="crm-sync", propagate=propagate) as block:
        with pytest.raises(RuntimeError, match="no span"):
            block.span  # noqa: B018 - the property raises
        with pipeline("run-1", step="a"), pipeline("run-1", step="b"):
            pass
        with pipeline("run-1", step="c"):
            pass
    names = {s.name: s for s in recorder.spans()}
    assert set(names) == {"step a", "step b", "step c"}
    assert names["step a"].parent is None and names["step c"].parent is None
    assert names["step b"].parent is not None  # b is nested inside a here
    assert names["step a"].context.trace_id != names["step c"].context.trace_id
    for span in names.values():
        assert _attr(span, "ctxflow.pipeline.id") == "run-1"
        assert _attr(span, "ctxflow.pipeline.name") == "crm-sync"


def test_pipeline_marks_reach_child_spans_and_the_baggage_only_when_propagated(
    recorder: _Recorder,
) -> None:
    """The pipeline keys are on every span of the block; only a propagated one is in the baggage."""
    with pipeline("run-1", name="job", propagate=True):
        assert baggage.get_baggage("ctxflow.pipeline.id") == "run-1"
        with agent_turn("bot"):
            pass
    with pipeline("run-2", name="job2"):
        assert baggage.get_all() == {}
        with agent_turn("bot"):
            pass
    propagated, local = recorder.spans()
    assert _attr(propagated, "ctxflow.pipeline.id") == "run-1"
    assert _attr(propagated, "ctxflow.pipeline.name") == "job"
    assert _attr(local, "ctxflow.pipeline.id") == "run-2"
    assert _attr(local, "ctxflow.pipeline.name") == "job2"


def test_attempt_needs_a_step() -> None:
    """`attempt` and `inputs` are valid only with a step."""
    with pytest.raises(ValueError, match="inputs and attempt need a step"):
        pipeline("run-1", attempt=2)
    with pytest.raises(ValueError, match="inputs and attempt need a step"):
        pipeline("run-1", inputs=["a"])


def test_the_default_keeps_every_mark_out_of_the_baggage(recorder: _Recorder) -> None:
    """No `propagate`: end user and pipeline are on the local spans, never in the baggage."""
    with conversation("conv-1", end_user_id="u1"), pipeline("run-1"):
        assert baggage.get_all() == {}
        with agent_turn("bot"):
            pass
    (turn,) = recorder.spans()
    assert _attr(turn, "ctxflow.end_user.id") == "u1"
    assert _attr(turn, "ctxflow.pipeline.id") == "run-1"


def test_propagate_puts_the_conversation_and_the_end_user_in_the_baggage() -> None:
    """With `propagate=True` the id and the end user travel; the title never does."""
    with conversation("conv-1", end_user_id="u1", title="T", propagate=True):
        assert {k: str(v) for k, v in baggage.get_all().items()} == {
            "ctxflow.conversation.id": "conv-1",
            "ctxflow.end_user.id": "u1",
        }


@pytest.mark.parametrize("kind", ["conversation", "pipeline"])
def test_an_error_goes_to_the_active_span_and_opens_none(recorder: _Recorder, kind: str) -> None:
    """Outside a step the error is recorded on the active span (event, ERROR) and propagates."""

    def block() -> conversation | pipeline:
        return conversation("conv-1") if kind == "conversation" else pipeline("run-1")

    tracer = recorder.provider.get_tracer("app")
    with (
        pytest.raises(RuntimeError, match="boom"),
        tracer.start_as_current_span(
            "request", record_exception=False, set_status_on_exception=False
        ),
        block(),
    ):
        raise RuntimeError("boom")
    (request,) = recorder.spans()
    assert request.name == "request"
    assert request.status.status_code is trace.StatusCode.ERROR
    assert [e.name for e in request.events] == ["exception"]
    # The run (or conversation) is on the event, and the span carries the same mark.
    mark = (
        {"ctxflow.conversation.id": "conv-1"}
        if kind == "conversation"
        else {"ctxflow.pipeline.id": "run-1"}
    )
    event_attributes = dict(request.events[0].attributes or {})
    assert {k: v for k, v in event_attributes.items() if k.startswith("ctxflow.")} == mark
    assert event_attributes["exception.message"] == "boom"
    assert {k: v for k, v in (request.attributes or {}).items() if k.startswith("ctxflow.")} == mark
    with pytest.raises(RuntimeError, match="boom"), block():
        raise RuntimeError("boom")
    assert len(recorder.spans()) == 1  # nothing new: no span was opened


@pytest.mark.parametrize(("outer_propagates", "inner_propagates"), [(0, 0), (1, 1), (0, 1), (1, 0)])
def test_the_same_id_reopens_the_conversation_and_another_id_inherits_nothing(
    recorder: _Recorder, outer_propagates: int, inner_propagates: int
) -> None:
    """Same id keeps the outer title and end user; another id keeps neither, in every mode mix."""
    outer = conversation("c1", end_user_id="u1", title="T", propagate=bool(outer_propagates))
    with outer:
        with conversation("c1", propagate=bool(inner_propagates)):
            same_baggage = {k: str(v) for k, v in baggage.get_all().items()}
            with agent_turn("same"):
                pass
        with conversation("c2", propagate=bool(inner_propagates)):
            other_baggage = {k: str(v) for k, v in baggage.get_all().items()}
            with agent_turn("other"):
                pass
    same, other = recorder.spans()
    assert _attr(same, "ctxflow.end_user.id") == "u1"
    assert _attr(same, "ctxflow.conversation.title") == "T"
    assert _attr(other, "ctxflow.conversation.id") == "c2"
    assert _attr(other, "ctxflow.end_user.id") is None
    assert _attr(other, "ctxflow.conversation.title") is None
    # The end user is in the baggage only when the inner block propagates, and never for another id.
    assert other_baggage == ({"ctxflow.conversation.id": "c2"} if inner_propagates else {})
    assert same_baggage == (
        {"ctxflow.conversation.id": "c1", "ctxflow.end_user.id": "u1"} if inner_propagates else {}
    )


def test_the_same_id_reopens_from_the_incoming_baggage(recorder: _Recorder) -> None:
    """Incoming baggage: the same id keeps its end user, another id does not."""
    ctx = baggage.set_baggage("ctxflow.conversation.id", "c1")
    ctx = baggage.set_baggage("ctxflow.end_user.id", "u1", ctx)
    token = context.attach(ctx)
    try:
        with conversation("c1"), agent_turn("same"):
            pass
        with conversation("c2"), agent_turn("other"):
            pass
    finally:
        context.detach(token)
    same, other = recorder.spans()
    assert _attr(same, "ctxflow.end_user.id") == "u1"
    assert _attr(other, "ctxflow.end_user.id") is None


def test_a_local_mark_replaces_the_baggage_conversation_as_a_whole(recorder: _Recorder) -> None:
    """Baggage attached inside a block (incoming headers) never fills the block's end user."""
    with conversation("c2"):
        ctx = baggage.set_baggage("ctxflow.conversation.id", "c1")
        ctx = baggage.set_baggage("ctxflow.end_user.id", "u1", ctx)
        token = context.attach(ctx)
        try:
            with agent_turn("t"):
                pass
        finally:
            context.detach(token)
    (span,) = recorder.spans()
    assert _attr(span, "ctxflow.conversation.id") == "c2"
    assert _attr(span, "ctxflow.end_user.id") is None


def test_a_pipeline_error_outside_a_step_carries_the_run_name_on_the_event(
    recorder: _Recorder,
) -> None:
    """The exception event has the run id and the name; the span has them too."""
    tracer = recorder.provider.get_tracer("app")
    with (
        pytest.raises(RuntimeError, match="boom"),
        tracer.start_as_current_span("job", record_exception=False, set_status_on_exception=False),
        pipeline("run-1", name="crm-sync"),
    ):
        raise RuntimeError("boom")
    (job,) = recorder.spans()
    attributes = dict(job.events[0].attributes or {})
    assert attributes["ctxflow.pipeline.id"] == "run-1"
    assert attributes["ctxflow.pipeline.name"] == "crm-sync"
    assert job.attributes is not None
    assert job.attributes["ctxflow.pipeline.id"] == "run-1"
    assert job.attributes["ctxflow.pipeline.name"] == "crm-sync"


def test_conversation_and_pipeline_warn_once_when_the_block_marks_no_span(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A block that marks no span warns once per helper; an active or inner span is a mark."""
    monkeypatch.setattr(importlib.import_module("ctxflow_otel._scope"), "_warned", set())
    provider = TracerProvider()
    provider.add_span_processor(IdentityProcessor())
    monkeypatch.setattr(trace, "get_tracer", lambda name, *_: provider.get_tracer(name))

    def warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "ctxflow_otel._scope"]

    with caplog.at_level(logging.WARNING, logger="ctxflow_otel._scope"):
        with conversation("c-1"), agent_turn("a"):  # a span starts inside: no warning
            pass
        with (
            provider.get_tracer("t").start_as_current_span("request"),  # a span is active
            conversation("c-2"),
            pipeline("p-1"),
        ):
            pass
        with conversation("c-5"), conversation("c-5"), agent_turn("a"):  # a reopen shares the mark
            pass
        with pipeline("p-5"), pipeline("p-5"), agent_turn("a"):
            pass
        sampled_out = TracerProvider(sampler=ALWAYS_OFF)  # a span is active, but does not record
        with (
            sampled_out.get_tracer("t").start_as_current_span("request"),
            conversation("c-6"),
            pipeline("p-6"),
        ):
            pass
        assert warnings() == []
        for _ in range(2):
            with conversation("c-3"):
                pass
        assert len(warnings()) == 1
        assert "conversation marked no span" in warnings()[0]
        with pipeline("p-2"):
            pass
        assert len(warnings()) == 2
        assert "pipeline marked no span" in warnings()[1]


def test_step_warns_once_outside_a_pipeline_and_not_inside_one(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step with no pipeline around warns once per process; inside a pipeline it does not."""
    monkeypatch.setattr(importlib.import_module("ctxflow_otel._scope"), "_warned", set())

    def warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "ctxflow_otel._scope"]

    with caplog.at_level(logging.WARNING, logger="ctxflow_otel._scope"):
        with pipeline("run-1"), step("inside"):
            pass
        assert warnings() == [], "inside a pipeline"
        for _ in range(2):
            with step("outside"):
                pass
        assert len(warnings()) == 1, "outside a pipeline, twice"
        assert "belongs to no run" in warnings()[0], "the text of the warning"


def test_a_conversation_handle_writes_on_the_turn_of_its_own_block(recorder: _Recorder) -> None:
    """The handle of an outer `conversation(turn=)` writes on its own turn, in a nested one too."""
    with conversation("c1", turn="a") as outer, conversation("c1", turn="b"):
        outer.set_input("for-a")
    inputs = {s.name: (s.attributes or {}).get("input.value") for s in recorder.spans()}
    assert inputs == {"invoke_agent a": "for-a", "invoke_agent b": None}
