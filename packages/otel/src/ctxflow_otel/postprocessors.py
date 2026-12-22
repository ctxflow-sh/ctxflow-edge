"""LlamaIndex node postprocessors as `retrieval.select` steps, with no code of the application.

`init()` and `ctxflow-instrument` wrap the public `postprocess_nodes` and `apostprocess_nodes` of
`BaseNodePostprocessor`, so every filter and reranker reports what it received and what it kept,
with the attributes and item rules of `selection()`. Nothing is imported until the app imports
LlamaIndex. A span is never the current one, so the spans made inside the call keep their parent.
The step of a postprocessor called inside another one is a child of the outer step, if the outer
call is still running and both are in the same trace. Spans are made when the outermost call
returns, with the times of each call: only then is it known which calls get a step, so no step ever
hangs from a span that was not made.

A call gets no step only when another span is known to hold it. A reranker span of OpenInference
of this provider: exactly the received nodes as input documents and the returned ones as output
documents. A `selection` of the application opened inside the call: the same items received and
the returned ones kept. A `selection` around the call, whose result is not known yet: the same
items received. Items are the same with the same text hashes or the same ids, in the same order.
In doubt the step is written. A failure
here never changes what the call returns or raises. Opt out with
`OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=ctxflow_llamaindex_select` (or `*`); `llama_index`, which
is about OpenInference, leaves these steps on.

Limits: inside a `selection` over the same nodes, the first filter is not reported apart; a span
of the application between a `selection` and the call gives a repeated step; the text of every
node is hashed, which costs time with thousands of nodes; under an unsampled parent no step is
made, also with a sampler that would keep it (`ALWAYS_ON`); a span of the application around the
rerank event gives a repeated step.
"""

import contextlib
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Final

import wrapt
from ctxflow_semconv import (
    RETRIEVAL_ITEM_HASHES,
    RETRIEVAL_ITEM_IDS,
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
from opentelemetry.context import Context
from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.instrumentation.utils import is_instrumentation_enabled, unwrap
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import NonRecordingSpan, Span, SpanKind, StatusCode
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._scope import record_failure, warn_once
from ctxflow_otel._version import dist_version
from ctxflow_otel.identity import MAX_VALUE_LENGTH
from ctxflow_otel.instrumentors import is_disabled, library_installed
from ctxflow_otel.selection import (
    _describe,
    _kept_attributes,
    _lists,
    _snapshot,
    start_listeners,
)
from ctxflow_otel.text import text_hash

__all__ = ["LlamaIndexPostprocessorInstrumentor", "instrument_postprocessors"]

_log = logging.getLogger(__name__)
_NAME: Final = "ctxflow_llamaindex_select"  # the entry point name
_MODULE: Final = "llama_index.core.postprocessor.types"
_SYNC: Final = "postprocess_nodes"
_ASYNC: Final = "apostprocess_nodes"
_OPENINFERENCE: Final = "openinference.instrumentation.llama_index"
_INPUT: Final = (SELECTION_INPUT_HASHES, SELECTION_INPUT_IDS)
_RERANKER_INPUT: Final = "reranker.input_documents."  # OpenInference
_RERANKER_OUTPUT: Final = "reranker.output_documents."


@dataclass(slots=True)
class _Call:
    """One postprocessor call."""

    instance: object
    name: str
    context: Context  # where the call started
    received: dict[str, AttributeValue]
    start: int
    outer: "_Call | None"  # the call this one was made inside
    nests: bool  # its step can be a child of the step of `outer`
    token: "Token[_Call | None] | None" = None
    reranker: ReadableSpan | None = None  # the span current at its last rerank event
    # Selection steps opened inside the call with the same input.
    selections: list[ReadableSpan] = field(default_factory=list)
    covered: bool = False  # another span holds it: it gets no step
    end: int = 0  # when it returned or raised
    ended: bool = False  # it waits for no more inner calls
    kept: dict[str, AttributeValue] = field(default_factory=dict)
    error: BaseException | None = None
    inner: "list[_Call]" = field(default_factory=list)  # finished calls waiting for this one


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


def _same_items(
    ours: Mapping[str, AttributeValue],
    theirs_attributes: Mapping[str, AttributeValue],
    keys: tuple[str, str],
) -> bool:
    """True if both have the same items under these `keys` (hashes, ids): as many text hashes, all
    present and in the same order, or the same ids."""
    for key in keys:
        mine, theirs = ours.get(key), theirs_attributes.get(key)
        if not isinstance(mine, list) or not isinstance(theirs, list | tuple):
            continue
        if mine == list(theirs) and all(mine):
            return True
    return False


def _in_selection_of(received: Mapping[str, AttributeValue]) -> bool:
    """True if the current span is an open selection step that received the same items."""
    span = trace.get_current_span()
    return (
        isinstance(span, ReadableSpan)
        and span.is_recording()
        and span.name == RETRIEVAL_SELECT_SPAN
        and _same_items(received, span.attributes or {}, _INPUT)
    )


def _selection_started(span: Span, attributes: Mapping[str, AttributeValue]) -> None:
    """Keep a selection of the application that opens inside a call with the same input: it may
    be the step of that call."""
    call = _current.get()
    if call is None or call.ended or not isinstance(span, ReadableSpan) or not span.is_recording():
        return
    if _same_items(call.received, attributes, _INPUT):
        call.selections.append(span)


def _nests(outer: _Call) -> bool:
    """True if a call made here can hang from the step of `outer`: it is in the same trace."""
    span = trace.get_current_span()
    here = span.get_span_context()
    there = trace.get_current_span(outer.context).get_span_context()
    if there.is_valid:
        return here.trace_id == there.trace_id
    # `outer` started with no span: only the one OpenInference makes for a call is known to be of
    # it. Any other can be of a new trace of the application.
    scope = getattr(span, "instrumentation_scope", None)
    return not here.is_valid or getattr(scope, "name", None) == _OPENINFERENCE


def _documents_are(
    attributes: Mapping[str, AttributeValue], prefix: str, ids: object, hashes: object
) -> bool:
    """True if the documents written under `prefix` are exactly the items with these `ids` and
    text `hashes`. False with none: nothing shows that they were recorded."""
    if not isinstance(ids, list) or not isinstance(hashes, list) or not ids:
        return False
    if f"{prefix}{len(ids)}.document.id" in attributes:
        return False
    for index, (item_id, digest) in enumerate(zip(ids, hashes, strict=True)):
        document = f"{prefix}{index}.document."
        content = attributes.get(f"{document}content")
        written = text_hash(content) if isinstance(content, str) else None
        if attributes.get(f"{document}id") != item_id or (written or "") != digest:
            return False
    return True


def _reranker_holds(span: ReadableSpan, call: _Call) -> bool:
    """True if `span` is an exported reranker span that says what `call` received and what it
    returned. False when that cannot be seen: a span that has not ended (no attributes yet),
    hidden or cut content, another provider."""
    processor = getattr(trace.get_tracer_provider(), "_active_span_processor", None)
    if processor is None or getattr(span, "_span_processor", None) is not processor:
        return False
    context_ = span.get_span_context()
    if context_ is None or not context_.trace_flags.sampled:
        return False
    attributes = span.attributes or {}
    received = (call.received.get(key) for key in (SELECTION_INPUT_IDS, SELECTION_INPUT_HASHES))
    if not _documents_are(attributes, _RERANKER_INPUT, *received):
        return False
    if call.error is not None:  # nothing was returned: the span must say that it failed
        return span.status.status_code is StatusCode.ERROR
    kept = (call.kept.get(key) for key in (RETRIEVAL_ITEM_IDS, RETRIEVAL_ITEM_HASHES))
    return _documents_are(attributes, _RERANKER_OUTPUT, *kept)


def _selection_holds(span: ReadableSpan, call: _Call) -> bool:
    """True if the selection step `span`, opened inside `call` with its input, also kept what the
    call returned (or failed as the call did)."""
    if call.error is not None:
        return span.status.status_code is StatusCode.ERROR
    keys = (RETRIEVAL_ITEM_HASHES, RETRIEVAL_ITEM_IDS)
    return _same_items(call.kept, span.attributes or {}, keys)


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
        if not is_instrumentation_enabled():
            return None
        current = trace.get_current_span().get_span_context()
        if current.is_valid and not current.trace_flags.sampled:
            return None  # nothing would be exported: do not hash for it
        outer = _current.get()
        running = outer is not None and not outer.ended
        # The same object again: the call is already being reported (a subclass that goes from
        # the async method to the sync one, or that splits its input).
        if outer is not None and running and outer.instance is instance:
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
            outer is not None and running and _nests(outer),
        )
        call.token = _current.set(call)
        return call
    except Exception:  # our failure must not break the code of the application
        _log.debug("could not read a postprocessor call", exc_info=True)
        return None


def _finish(call: _Call, result: object, error: BaseException | None) -> None:
    """Read how the call ended and, unless an outer call is still running, make the spans. It
    never raises."""
    call.end = time.time_ns()  # before the work below: it is not the time of the call
    try:
        if call.token is not None:
            with contextlib.suppress(ValueError):  # the call ended in another context
                _current.reset(call.token)
        call.error = error
        try:
            _read_kept(call, result)
            call.covered = any(_selection_holds(step, call) for step in call.selections) or (
                call.reranker is not None and _reranker_holds(call.reranker, call)
            )
        finally:
            outer = call.outer
            with _lock:
                call.ended = True
                waits = outer is not None and call.nests and not outer.ended
                if outer is not None and waits:
                    outer.inner.append(call)
            if not waits:
                _export(call, None)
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
    span = None
    try:
        if not call.covered:
            span = _span(call, outer)
    except Exception:  # for example an exception of the user whose text cannot be read
        _log.debug("could not report a postprocessor call", exc_info=True)
    call.error = None  # its traceback holds the frames that hold this call
    inner, call.inner = call.inner, []  # none is added once the call has ended
    for child in inner:
        _export(child, span)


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


def _rerank_watch() -> Any:
    """An event handler that keeps, for each call, the span of its rerank event: the one
    OpenInference writes the input documents on."""
    from llama_index.core.instrumentation.event_handlers import BaseEventHandler  # noqa: PLC0415
    from llama_index.core.instrumentation.events.rerank import ReRankStartEvent  # noqa: PLC0415

    class CtxflowRerankWatch(BaseEventHandler):
        @classmethod
        def class_name(cls) -> str:
            return "CtxflowRerankWatch"

        def handle(self, event: Any, **kwargs: Any) -> None:
            call = _current.get()
            if call is None or not isinstance(event, ReRankStartEvent):
                return
            span = trace.get_current_span()
            # The stand-in of OpenInference points elsewhere once its span ends: keep the span.
            span = getattr(span, "__wrapped__", span)
            call.reranker = span if isinstance(span, ReadableSpan) else None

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
                if _selection_started not in start_listeners:
                    start_listeners.append(_selection_started)
                self._owner = module.BaseNodePostprocessor
                wrapt.wrap_function_wrapper(self._owner, _SYNC, _wrap_sync)
                wrapt.wrap_function_wrapper(self._owner, _ASYNC, _wrap_async)
            except Exception:
                _log.warning("LlamaIndex postprocessors are not captured", exc_info=True)

        wrapt.register_post_import_hook(register, _MODULE)

    def _uninstrument(self, **kwargs: Any) -> None:
        self._active = False
        if _selection_started in start_listeners:
            start_listeners.remove(_selection_started)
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
