"""LlamaIndex node postprocessors as `retrieval.select` steps, with no code of the application.

`init()` and `ctxflow-instrument` wrap the public `postprocess_nodes` and `apostprocess_nodes` of
`BaseNodePostprocessor`, so every filter and reranker reports what it received and what it kept,
with the attributes and item rules of `selection()`. Nothing is imported until the app imports
LlamaIndex. A span is never the current one, so the spans made inside the call keep their parent.
The step of a postprocessor called inside another one is a child of the outer step. Spans are made
when the outermost call returns, with the times of each call: only then is it known which calls get
a step, so no step ever hangs from a span that was not made.

No step is made for a call that another span already describes: a reranker whose rerank event
OpenInference records (it has the input documents), or a call inside a `selection` of the
application that received the same items. A failure here never changes what the call returns or
raises. Opt out with `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=ctxflow_llamaindex_select` (or `*`);
`llama_index`, which is about OpenInference, leaves these steps on.
"""

import logging
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Final

import wrapt
from ctxflow_semconv import (
    RETRIEVAL_SELECT_SPAN,
    SELECTION_INPUT_HASHES,
    SELECTION_INPUT_IDS,
    SELECTION_INPUT_METADATA,
    SELECTION_INPUT_SCORES,
    SELECTION_NAME,
    TOOL_KIND,
    ToolKind,
)
from opentelemetry import context, trace
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY, Context
from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.instrumentation.utils import unwrap
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import NonRecordingSpan, Span, SpanKind
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._scope import record_failure, warn_once
from ctxflow_otel._version import dist_version
from ctxflow_otel.identity import MAX_VALUE_LENGTH
from ctxflow_otel.instrumentors import is_disabled, library_installed
from ctxflow_otel.selection import _describe, _kept_attributes, _lists, _snapshot

__all__ = ["LlamaIndexPostprocessorInstrumentor", "instrument_postprocessors"]

_log = logging.getLogger(__name__)
_NAME: Final = "ctxflow_llamaindex_select"  # the entry point name
_MODULE: Final = "llama_index.core.postprocessor.types"
_SYNC: Final = "postprocess_nodes"
_ASYNC: Final = "apostprocess_nodes"


@dataclass(slots=True)
class _Call:
    """One postprocessor call."""

    instance: object
    name: str
    context: Context  # where the call started
    received: dict[str, AttributeValue]
    start: int
    outer: "_Call | None"  # the call this one was made inside
    token: "Token[_Call | None] | None" = None
    reported: bool = False  # OpenInference records it as a reranker: it gets no step
    end: int = 0
    kept: dict[str, AttributeValue] = field(default_factory=dict)
    error: BaseException | None = None
    inner: "list[_Call]" = field(default_factory=list)  # finished calls waiting for this one
    done: bool = False
    span: Span | None = None


# The innermost postprocessor call of this context.
_current: ContextVar[_Call | None] = ContextVar("ctxflow_postprocessor_call", default=None)
_lock = threading.Lock()  # a call hands itself to the outer one, or finds that one finished


def _received(nodes: object) -> dict[str, AttributeValue]:
    """The `input_*` attributes of `nodes`, read before the call can change them."""
    snapshot = _snapshot(nodes)
    if snapshot is None:
        return {}
    return _lists(
        [_describe(node, None) for node in snapshot],
        SELECTION_INPUT_IDS,
        SELECTION_INPUT_HASHES,
        SELECTION_INPUT_SCORES,
        SELECTION_INPUT_METADATA,
    )


def _in_selection_of(received: Mapping[str, AttributeValue]) -> bool:
    """True if the current span is a selection step that received the same items."""
    span = trace.get_current_span()
    if not isinstance(span, ReadableSpan) or span.name != RETRIEVAL_SELECT_SPAN:
        return False
    attributes = span.attributes or {}
    keys = (SELECTION_INPUT_IDS, SELECTION_INPUT_HASHES)
    values = (received.get(key) for key in keys)
    return all(
        isinstance(value, list) and attributes.get(key) == tuple(value)
        for key, value in zip(keys, values, strict=True)
    )


def _here() -> Context:
    """The current context, with the identity of its span fixed now: an instrumentor can leave a
    stand-in there that points to another span once the one it stands for has ended."""
    current = context.get_current()
    span_context = trace.get_current_span(current).get_span_context()
    if not span_context.is_valid:
        return current
    return trace.set_span_in_context(NonRecordingSpan(span_context), current)


def _begin(instance: object, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> _Call | None:
    """The call to report, or None. It never raises."""
    try:
        outer = _current.get()
        # The same object again: the call is already being reported (a subclass that goes from
        # the async method to the sync one, or that splits its input).
        if context.get_value(_SUPPRESS_INSTRUMENTATION_KEY) or (
            outer is not None and outer.instance is instance and not outer.done
        ):
            return None
        received = _received(args[0] if args else kwargs.get("nodes"))
        if _in_selection_of(received):
            return None
        call = _Call(
            instance,
            type(instance).__name__[:MAX_VALUE_LENGTH],
            _here(),
            received,
            time.time_ns(),
            outer,
        )
        call.token = _current.set(call)
        return call
    except Exception:  # our failure must not break the code of the application
        _log.debug("could not read a postprocessor call", exc_info=True)
        return None


def _finish(call: _Call, result: object, error: BaseException | None) -> None:
    """Read how the call ended and, unless an outer call is still running, make the spans. It
    never raises."""
    try:
        if call.token is not None:
            _current.reset(call.token)
        call.end = time.time_ns()
        call.error = error
        try:
            _read_kept(call, result)
        finally:
            outer = call.outer
            with _lock:
                waits = outer is not None and not outer.done
                if outer is not None and waits:
                    outer.inner.append(call)
            if not waits:
                _export(call, None if outer is None else outer.span)
    except Exception:  # our failure must not break the code of the application
        _log.debug("could not report a postprocessor call", exc_info=True)


def _read_kept(call: _Call, result: object) -> None:
    """What the call returned, read now: an outer call can change the nodes afterwards."""
    if call.error is not None:
        return
    kept = _snapshot(result)
    if kept is not None:
        call.kept = _kept_attributes([_describe(node, None) for node in kept])
    else:
        warn_once(
            "postprocessor:kept",
            f"ctxflow: {call.name} did not return a list of nodes: what it kept is not sent",
        )


def _export(call: _Call, outer: Span | None) -> None:
    """Make the span of a call, a child of the step `outer` if there is one, then those of the
    calls made inside it. A call without a step leaves its inner ones where they ran."""
    try:
        if not call.reported:
            call.span = _span(call, outer)
    except Exception:  # for example an exception of the user whose text cannot be read
        _log.debug("could not report a postprocessor call", exc_info=True)
    with _lock:
        call.done = True
        inner, call.inner = call.inner, []
    for child in inner:
        _export(child, call.span)


def _span(call: _Call, outer: Span | None) -> Span:
    """The `retrieval.select` span of `call`, already ended."""
    span = trace.get_tracer("ctxflow_otel", dist_version("ctxflow-otel")).start_span(
        RETRIEVAL_SELECT_SPAN,
        context=call.context if outer is None else trace.set_span_in_context(outer, call.context),
        kind=SpanKind.INTERNAL,
        attributes={
            TOOL_KIND: ToolKind.SELECT.value,
            SELECTION_NAME: call.name,
            **call.received,
            **call.kept,
        },
        start_time=call.start,
        record_exception=False,
        set_status_on_exception=False,
    )
    try:
        if call.error is not None:
            record_failure(span, call.error, call.end)
    finally:
        span.end(end_time=call.end)
    return span


def _wrap_sync(
    wrapped: Callable[..., object],
    instance: object,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> object:
    call = _begin(instance, args, kwargs)
    if call is None:
        return wrapped(*args, **kwargs)
    try:
        result = wrapped(*args, **kwargs)
    except BaseException as exc:
        _finish(call, None, exc)
        raise
    _finish(call, result, None)
    return result


async def _wrap_async(
    wrapped: Callable[..., Awaitable[object]],
    instance: object,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> object:
    call = _begin(instance, args, kwargs)
    if call is None:
        return await wrapped(*args, **kwargs)
    try:
        result = await wrapped(*args, **kwargs)
    except BaseException as exc:
        _finish(call, None, exc)
        raise
    _finish(call, result, None)
    return result


def _openinference_active() -> bool:
    """True if the OpenInference LlamaIndex instrumentor is running."""
    module = sys.modules.get("openinference.instrumentation.llama_index")
    if module is None:
        return False
    return bool(module.LlamaIndexInstrumentor().is_instrumented_by_opentelemetry)


def _rerank_watch() -> Any:
    """An event handler that marks the calls OpenInference records as a reranker.

    It writes the input documents of a `ReRankStartEvent` on the span the event belongs to; an
    event with no span (an async reranker called on its own) is recorded nowhere.
    """
    from llama_index.core.instrumentation.event_handlers import BaseEventHandler  # noqa: PLC0415
    from llama_index.core.instrumentation.events.rerank import ReRankStartEvent  # noqa: PLC0415

    class CtxflowRerankWatch(BaseEventHandler):
        @classmethod
        def class_name(cls) -> str:
            return "CtxflowRerankWatch"

        def handle(self, event: Any, **kwargs: Any) -> None:
            call = _current.get()
            if call is None or not isinstance(event, ReRankStartEvent) or not event.span_id:
                return
            if _openinference_active():
                call.reported = True

    return CtxflowRerankWatch()


class LlamaIndexPostprocessorInstrumentor(BaseInstrumentor):
    """Wraps the LlamaIndex postprocessors when `llama_index.core` is (or gets) imported."""

    _active: bool = False
    _generation: int = 0  # a hook registered by an earlier instrument() must not run
    _owner: Any = None  # the wrapped class
    _handler: Any = None

    def instrumentation_dependencies(self) -> Collection[str]:
        """The LlamaIndex versions this capture is tested with."""
        return ("llama-index-core >= 0.14, < 0.15",)

    def _instrument(self, **kwargs: Any) -> None:
        self._active = True
        self._generation += 1
        generation = self._generation

        def register(module: Any) -> None:
            if generation != self._generation or not self._active or self._owner is not None:
                return
            try:  # this runs inside an import of the application
                from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]  # noqa: PLC0415

                self._handler = _rerank_watch()
                get_dispatcher().add_event_handler(self._handler)
                self._owner = module.BaseNodePostprocessor
                wrapt.wrap_function_wrapper(self._owner, _SYNC, _wrap_sync)
                wrapt.wrap_function_wrapper(self._owner, _ASYNC, _wrap_async)
            except Exception:
                _log.warning("LlamaIndex postprocessors are not captured", exc_info=True)

        wrapt.register_post_import_hook(register, _MODULE)

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        if self._owner is not None:
            for name in (_SYNC, _ASYNC):
                unwrap(self._owner, name)
            self._owner = None
        if self._handler is not None:
            from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]  # noqa: PLC0415

            handlers = get_dispatcher().event_handlers
            if self._handler in handlers:
                handlers.remove(self._handler)
            self._handler = None


def instrument_postprocessors() -> bool:
    """Capture the LlamaIndex postprocessors. Idempotent; `init()` calls this.

    Returns False (and does nothing) without a supported `llama-index-core` or when it is opted
    out. `ctxflow-instrument` gets the same instrumentor through its entry point.
    """
    if is_disabled(_NAME) or not library_installed("llama_index.core"):
        return False
    instrumentor = LlamaIndexPostprocessorInstrumentor()
    conflict = get_dependency_conflicts(instrumentor.instrumentation_dependencies())
    if conflict is not None:
        _log.warning("LlamaIndex postprocessors are not captured: %s", conflict)
        return False
    if not instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.instrument()
    return True
