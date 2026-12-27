"""The Haystack tracer of ctxflow: every Haystack operation as an OpenTelemetry span.

The state of a span lives in the OpenTelemetry context, so it follows the span across the threads
and tasks that Haystack starts, and it is attached and detached with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
from collections.abc import Iterator
from contextvars import Token
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

from ctxflow_otel.failure import error_type, record_failure
from ctxflow_semconv import (
    AGENT_NAME,
    AGENT_OPERATION,
    CTXFLOW_TOOL_NAME,
    LLM_OPERATION,
    OPERATION_EXECUTE_TOOL,
    OPERATION_INVOKE_AGENT,
    TOOL_CALL_ID,
    TOOL_KIND,
    AgentOperation,
    LlmOperation,
    ToolKind,
)
from haystack import SuperComponent
from haystack.components.agents import Agent
from haystack.components.generators.chat.llm import LLM
from haystack.core.errors import PipelineRuntimeError
from haystack.dataclasses import ChatRole, ToolCall
from haystack.tools.errors import ToolInvocationError
from haystack.tracing.tracer import NullSpan, Tracer
from haystack.tracing.tracer import Span as HaystackSpan
from haystack.tracing.utils import coerce_tag_value
from haystack_integrations.components.connectors.ctxflow.attributes import (
    INPUT_VALUE,
    OUTPUT_VALUE,
    last_text,
    text_of,
    write_model_call,
)
from opentelemetry import context, trace
from opentelemetry.context import Context
from opentelemetry.trace import INVALID_SPAN, Span, StatusCode
from opentelemetry.util.types import AttributeValue

__all__ = [
    "NO_KIND",
    "CtxflowSpan",
    "CtxflowTracer",
    "llm_call",
    "log_failure",
    "running_span",
]

_log = logging.getLogger(__name__)
# A component made of a pipeline. `@super_component` classes derive from the private base of
# `SuperComponent` only: the last class of its MRO that its own module defines.
SUPER_COMPONENT: type = [
    cls for cls in SuperComponent.__mro__ if cls.__module__ == SuperComponent.__module__
][-1]
# Never a retriever, ranker or model: an agent is its own turn (its sockets show state and prompt
# variables), and the pipeline of a super component gives its spans.
NO_KIND = (Agent, SUPER_COMPONENT)
_failure_logged = threading.Event()

_SPAN_KEY = context.create_key("ctxflow.haystack.span")
_LLM_KEY = context.create_key("ctxflow.haystack.llm")  # inside a direct call of `LLM`
_AGENT_RUN = "haystack.agent.run"
_AGENT_STEP_LLM = "haystack.agent.step.llm"
_COMPONENT_RUN = "haystack.component.run"
_DIRECT_RUN = "ctxflow.component.run"  # a component that the app calls, not a pipeline
_COMPONENTS = (_COMPONENT_RUN, _DIRECT_RUN)
_PIPELINE_RUN = "haystack.pipeline.run"
_CHAT_RUN = "haystack.chat_generator.run"
_MODEL_RUNS = (_AGENT_STEP_LLM, _CHAT_RUN)
_TOOL_RUN = "haystack.agent.step.tool"
_DEFAULT_AGENT_NAME = "Agent"
_CONTENT_ENV = "HAYSTACK_CONTENT_TRACING_ENABLED"

# The plain (not content) tags that are sent. An allow list: Haystack also puts inputs, tool
# definitions and state schemas under plain tags, and a later release may add more.
_PLAIN_TAGS = frozenset(
    {
        "haystack.agent.hook.compaction.compacted",
        "haystack.agent.hook.compaction.estimated_context_tokens",
        "haystack.agent.hook.compaction.strategy",
        "haystack.agent.hook.compaction.target_tokens",
        "haystack.agent.hook.compaction.triggered",
        "haystack.agent.hook.human_in_the_loop.strategy.decision",
        "haystack.agent.hook.human_in_the_loop.strategy.type",
        "haystack.agent.hook.name",
        "haystack.agent.hook.point",
        "haystack.agent.hook.tool_budget.rejected_count",
        "haystack.agent.hook.type",
        "haystack.agent.exit_conditions",
        "haystack.agent.max_steps",
        "haystack.agent.step",
        "haystack.agent.steps_taken",
        "haystack.component.fully_qualified_type",
        "haystack.component.name",
        "haystack.component.type",
        "haystack.component.visits",
        "haystack.pipeline.execution_mode",
        "haystack.pipeline.max_runs_per_component",
        "haystack.tool.call.id",
        "haystack.tool.name",
    }
)


class _Role(Enum):
    """What a Haystack operation is for ctxflow."""

    AGENT = auto()
    MODEL = auto()
    TOOL = auto()
    PLAIN = auto()


def log_failure(exc: Exception) -> None:
    """Telemetry never breaks the app: the first failure is logged, the rest are silent."""
    if not _failure_logged.is_set():
        _failure_logged.set()
        _log.warning("ctxflow: tracing a Haystack operation failed (logged once)", exc_info=exc)


def _role(operation: str, tags: dict[str, Any]) -> _Role:
    if operation == _AGENT_RUN:
        return _Role.AGENT
    if operation == _TOOL_RUN:
        return _Role.TOOL
    if operation in _MODEL_RUNS:
        return _Role.MODEL
    if operation in _COMPONENTS and _is_model_component(tags):
        return _Role.MODEL
    return _Role.PLAIN


def _is_model_component(tags: dict[str, Any]) -> bool:
    """A model has `replies` out and not in (a router or joiner forwards them)."""
    qualified = tags.get("haystack.component.fully_qualified_type")
    return (
        "replies" in tags.get("haystack.component.output_spec", {})
        and "replies" not in tags.get("haystack.component.input_spec", {})
        and not any(_is_a(base, qualified) for base in NO_KIND)
    )


def _is_a(base: type, qualified_name: object) -> bool:
    """Whether the class of that name is `base` or a subclass of it."""
    pending: list[type] = [base]
    while pending:
        cls = pending.pop()
        if f"{cls.__module__}.{cls.__name__}" == qualified_name:
            return True
        pending.extend(cls.__subclasses__())
    return False


def _execution() -> tuple[int, object]:
    """The thread and task that run now: a context token is only good in the one that made it."""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return threading.get_ident(), task


def _left_behind(span: CtxflowSpan, operation: str) -> bool:
    """Whether `span`, though current, cannot be the parent of `operation`."""
    # An abandoned async generator leaves its span current in the consumer. Haystack puts only
    # components directly under a pipeline run, so anything else there is a later run.
    return span.operation == _PIPELINE_RUN and operation != _COMPONENT_RUN


def _outside_left_behind(ctx: Context, operation: str) -> Context:
    """`ctx` without the Haystack spans that cannot be the parent of `operation`."""
    while True:
        state = context.get_value(_SPAN_KEY, ctx)
        if not (
            isinstance(state, CtxflowSpan)
            and _left_behind(state, operation)
            and trace.get_current_span(ctx) is state.raw  # else the app's own span is on top
        ):
            return ctx
        outer = state.outer
        ctx = trace.set_span_in_context(trace.get_current_span(outer) or INVALID_SPAN, ctx)
        ctx = context.set_value(_SPAN_KEY, context.get_value(_SPAN_KEY, outer), ctx)


def running_span() -> CtxflowSpan | None:
    """The Haystack span that is running."""
    state = context.get_value(_SPAN_KEY)
    return state if isinstance(state, CtxflowSpan) and not state.ended else None


@contextlib.contextmanager
def llm_call() -> Iterator[None]:
    """A direct call of Haystack's `LLM`: the agent run inside it is no agent turn."""
    token = context.attach(context.set_value(_LLM_KEY, True))
    try:
        yield
    finally:
        context.detach(token)


@dataclass(eq=False)
class CtxflowSpan(HaystackSpan):
    """One Haystack operation: the Haystack interface over an OpenTelemetry span."""

    raw: Span
    operation: str
    role: _Role
    label: str | None
    parent: CtxflowSpan | None
    tracer: CtxflowTracer
    outer: Context  # the context the span started in
    context: Context = field(init=False)  # the one with this span as the current one
    ended: bool = False
    tool_calls: list[ToolCall] = field(default_factory=list)  # of the model reply of an agent step
    asked: bool = False  # the question of an agent run came from its first model call
    llm_component: bool = False  # the run of an `LLM` component: no agent turn under it
    component_type: object = None  # the class that a `component.run` span is about
    covers: object = None  # the component instance whose call this span is
    fallback: bool = False  # the call of a fallback generator: one model call

    def raw_span(self) -> Span:
        """The OpenTelemetry span."""
        return self.raw

    def get_correlation_data_for_logs(self) -> dict[str, Any]:
        """Trace and span ids."""
        ids = self.raw.get_span_context()
        return {
            "trace_id": trace.format_trace_id(ids.trace_id),
            "span_id": trace.format_span_id(ids.span_id),
        }

    def set_tag(self, key: str, value: Any) -> None:
        """A plain tag: only the ones known to carry no content are sent."""
        try:
            if key == "haystack.tool.error" and value:
                self._fail_tool()
            elif key in _PLAIN_TAGS:
                self.raw.set_attribute(key, coerce_tag_value(value))
        except Exception as exc:
            log_failure(exc)

    def set_content_tag(self, key: str, value: Any) -> None:
        """A content tag. ctxflow decides what of it is sent, not Haystack's own switch."""
        try:
            if self.role is _Role.AGENT:
                self._agent_content(key, value)
            elif self.role is _Role.MODEL:
                self._model_content(key, value)
            elif self.role is _Role.TOOL:
                self._tool_content(key, value)
        except Exception as exc:
            log_failure(exc)

    def fail(self, exc: BaseException) -> None:
        """Mark the span as failed by `exc`; its message and traceback are content."""
        # A pipeline wraps what a component raised: the cause says what happened.
        if isinstance(exc, PipelineRuntimeError) and exc.__cause__ is not None:
            cause = exc.__cause__
        else:
            cause = exc
        if self.tracer.content:
            record_failure(self.raw, cause)
        else:
            self.raw.set_attribute("error.type", error_type(cause))
            self.raw.set_status(StatusCode.ERROR)

    def _fail_tool(self) -> None:
        kind = ToolInvocationError
        self.raw.set_attribute("error.type", f"{kind.__module__}.{kind.__qualname__}")
        self.raw.set_status(StatusCode.ERROR)

    def _text(self, key: str, value: object) -> None:
        if self.tracer.content and value is not None:
            self.raw.set_attribute(key, text_of(value))

    def _agent_content(self, key: str, value: object) -> None:
        if not isinstance(value, dict):
            return
        question = last_text(value.get("messages"), ChatRole.USER)
        if key == "haystack.agent.input":
            self._text(INPUT_VALUE, question)
        elif key == "haystack.agent.output":
            answer = value.get("last_message")
            self._text(OUTPUT_VALUE, getattr(answer, "text", None) or None)

    def _model_content(self, key: str, value: object) -> None:
        side = "input" if key.endswith(".input") else "output"
        messages = write_model_call(self.raw, side, value, self.tracer.content)
        step = self.parent
        if self.operation != _AGENT_STEP_LLM or step is None:
            return
        if side == "output":
            step.tool_calls = [call for message in messages for call in message.tool_calls]
            return
        # The first call of the run has the question as the model gets it, prompt template and all.
        agent = step.parent
        if agent is not None and agent.role is _Role.AGENT and not agent.asked:
            agent.asked = True
            agent._text(INPUT_VALUE, last_text(messages, ChatRole.USER))

    def _tool_content(self, key: str, value: object) -> None:
        if key == "haystack.agent.step.tool.input":
            self._write_call_id(value)
            self._text(INPUT_VALUE, value)
        elif key == "haystack.agent.step.tool.result":
            self._text(OUTPUT_VALUE, value)
        elif key == "haystack.agent.step.tool.output":
            # Haystack sets this one inside its `except` block when the tool failed; older
            # releases send no `haystack.tool.error` tag, so this is how to tell.
            error = sys.exception()
            if isinstance(error, ToolInvocationError) and value == {"error": str(error)}:
                self._fail_tool()
                value = str(error)
            self._text(OUTPUT_VALUE, value)

    def _write_call_id(self, arguments: object) -> None:
        """The id the model gave to this call, found by the arguments object itself.

        Two calls can have equal arguments and a hook can rewrite them: without exactly one match
        there is no id, never a guess."""
        calls = self.parent.tool_calls if self.parent is not None else []
        name = self.label
        matches = [c for c in calls if c.arguments is arguments and c.tool_name == name]
        if len(matches) == 1 and matches[0].id:
            self.raw.set_attribute(TOOL_CALL_ID, matches[0].id)


class _CurrentSpan(HaystackSpan):
    """What `current_span()` gives: the running span, if any, and the context of this call."""

    # Haystack hands it to its worker threads as their parent: they start from that context.

    def __init__(self, span: CtxflowSpan | None) -> None:
        self.span = span
        self.context = context.get_current()

    def raw_span(self) -> Span | None:
        return self.span.raw if self.span is not None else None

    def get_correlation_data_for_logs(self) -> dict[str, Any]:
        return self.span.get_correlation_data_for_logs() if self.span is not None else {}

    def set_tag(self, key: str, value: Any) -> None:
        if self.span is not None:
            self.span.set_tag(key, value)

    def set_content_tag(self, key: str, value: Any) -> None:
        if self.span is not None:
            self.span.set_content_tag(key, value)


def _origin(operation: str, parent_span: HaystackSpan | None) -> tuple[Context, CtxflowSpan | None]:
    """The context a new span starts from, that of its caller, and its parent Haystack span."""
    ctx = _outside_left_behind(context.get_current(), operation)
    caller: Context | None = None
    given: CtxflowSpan | None = None
    if isinstance(parent_span, _CurrentSpan):
        caller, given = parent_span.context, parent_span.span
    elif isinstance(parent_span, CtxflowSpan):
        caller, given = parent_span.context, parent_span
    # A worker thread has no span: it starts from the context Haystack's parent gives.
    if caller is not None and not trace.get_current_span(ctx).get_span_context().is_valid:
        ctx = _outside_left_behind(caller, operation)
    if given is not None and not _left_behind(given, operation):
        return ctx, given
    current = context.get_value(_SPAN_KEY, ctx)
    return ctx, current if isinstance(current, CtxflowSpan) else None


class CtxflowTracer(Tracer):
    """Haystack tracer that writes ctxflow spans.

    `content` None follows `HAYSTACK_CONTENT_TRACING_ENABLED` (read when a span is written, so
    that the app can set it late), and is on if the variable is not set."""

    def __init__(self, content: bool | None = None) -> None:
        """Keep the content switch."""
        self.explicit_content = content
        self._tracer = trace.get_tracer("haystack_integrations.ctxflow")

    @property
    def content(self) -> bool:
        """Whether text is sent."""
        if self.explicit_content is not None:
            return self.explicit_content
        value = os.environ.get(_CONTENT_ENV)
        return value is None or value.strip().lower() == "true"

    @contextlib.contextmanager
    def trace(
        self,
        operation_name: str,
        tags: dict[str, Any] | None = None,
        parent_span: HaystackSpan | None = None,
    ) -> Iterator[HaystackSpan]:
        """A span around one Haystack operation."""
        opened = None
        try:
            opened = self._open(operation_name, tags or {}, parent_span)
        except Exception as exc:
            log_failure(exc)
        if opened is None:  # outside the `except`: the app's errors must not chain ours
            yield NullSpan()
            return
        span, token, execution = opened
        try:
            yield span
        except (GeneratorExit, asyncio.CancelledError):
            raise  # the consumer stopped, nothing failed
        except BaseException as exc:
            try:
                span.fail(exc)
            except Exception as failure:
                log_failure(failure)
            raise
        finally:
            self._close(span, token, execution)

    def current_span(self) -> HaystackSpan:
        """The Haystack span that is running, seen from this call."""
        try:
            return _CurrentSpan(running_span())
        except Exception as exc:
            log_failure(exc)
        return NullSpan()

    @contextlib.contextmanager
    def direct_call(self, cls: type, model: bool) -> Iterator[HaystackSpan]:
        """A span around a call of a component of class `cls` that no one else traces."""
        tags = {
            "haystack.component.name": cls.__name__,
            "haystack.component.type": cls.__name__,
            "haystack.component.fully_qualified_type": f"{cls.__module__}.{cls.__name__}",
            "haystack.component.output_spec": {"replies": None} if model else {},
        }
        with self.trace(_DIRECT_RUN, tags, parent_span=self.current_span()) as span:
            yield span

    def _open(
        self, operation: str, tags: dict[str, Any], parent_span: HaystackSpan | None
    ) -> tuple[CtxflowSpan, Token[Context], tuple[int, object]] | None:
        running = running_span()
        # The attempts of a fallback generator are part of its own model call.
        if operation in _MODEL_RUNS and running is not None and running.fallback:
            return None
        execution = _execution()
        ctx, parent = _origin(operation, parent_span)
        role = _role(operation, tags)
        llm = parent is not None and parent.llm_component
        if role is _Role.AGENT and (llm or context.get_value(_LLM_KEY, ctx)):
            role = _Role.PLAIN
        name = operation
        label: str | None = None
        attributes: dict[str, AttributeValue] = {}
        if role is _Role.AGENT:
            # Haystack agents have no name: the component or the tool that holds this one.
            agent = (parent.label if parent is not None else None) or _DEFAULT_AGENT_NAME
            name = f"{OPERATION_INVOKE_AGENT} {agent}"
            attributes = {AGENT_OPERATION: AgentOperation.INVOKE.value, AGENT_NAME: agent}
        elif role is _Role.TOOL:
            label = str(tags["haystack.tool.name"])
            name = f"{OPERATION_EXECUTE_TOOL} {label}"
            attributes = {TOOL_KIND: ToolKind.TOOL.value, CTXFLOW_TOOL_NAME: label}
        elif role is _Role.MODEL:
            name = LlmOperation.CHAT.value
            attributes = {LLM_OPERATION: LlmOperation.CHAT.value}
        if operation in _COMPONENTS:
            name = label = str(tags["haystack.component.name"])
        raw = self._tracer.start_span(
            name,
            context=ctx,
            attributes=attributes,
            record_exception=False,
            set_status_on_exception=False,
        )
        component_type = tags.get("haystack.component.fully_qualified_type")
        span = CtxflowSpan(
            raw=raw,
            operation=operation,
            role=role,
            label=label,
            parent=parent,
            tracer=self,
            outer=ctx,
            # `LLM` is built on `Agent` but is a plain model call, whatever its user named it.
            llm_component=operation in _COMPONENTS and _is_a(LLM, component_type),
            component_type=component_type,
        )
        for key, value in tags.items():
            span.set_tag(key, value)
        span.context = context.set_value(_SPAN_KEY, span, trace.set_span_in_context(raw, ctx))
        return span, context.attach(span.context), execution

    def _close(
        self, span: CtxflowSpan, token: Token[Context], execution: tuple[int, object]
    ) -> None:
        try:
            span.ended = True
            # An abandoned async generator is closed from another task: nothing to restore there.
            if _execution() == execution:
                context.detach(token)
            span.raw.end()
        except Exception as exc:
            log_failure(exc)
