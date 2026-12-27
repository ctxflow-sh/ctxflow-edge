"""Spans for the components of a Haystack app, also the ones called directly.

Haystack traces what a pipeline or an agent runs, not a component that the app calls. So the
`run` methods of the component classes are wrapped: a model, a retriever or a ranker gets a span,
unless Haystack already made one for this call. The wrapper also adds the returned items to the
span of a retriever or a ranker, whoever made it.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import logging
import threading
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from enum import Enum, auto
from numbers import Real
from types import ModuleType
from typing import TYPE_CHECKING, ParamSpec, TypeVar

import wrapt
from ctxflow_otel.items import item_attributes
from ctxflow_semconv import CTXFLOW_TOOL_NAME, TOOL_KIND, ToolKind
from haystack import Document, SuperComponent, component
from haystack.components.generators.chat.llm import LLM
from haystack.tracing.tracer import tracer as haystack_tracer
from haystack_integrations.components.connectors.ctxflow.attributes import INPUT_VALUE, text_of
from haystack_integrations.components.connectors.ctxflow.tracer import (
    NO_KIND,
    CtxflowSpan,
    CtxflowTracer,
    llm_call,
    log_failure,
    running_span,
)
from opentelemetry import context

if TYPE_CHECKING:
    from haystack.core.component.sockets import Sockets

__all__ = ["instrument_components"]

_log = logging.getLogger(__name__)
_P = ParamSpec("_P")
_R = TypeVar("_R")
_WRAPPED = "__ctxflow_wrapped__"
_FALLBACK = "haystack.components.generators.chat.fallback.FallbackChatGenerator"
_MODEL_OPERATIONS = ("haystack.agent.step.llm", "haystack.chat_generator.run")
# The Haystack modules whose worker threads run components without the caller's context.
_THREADED_MODULES = (
    "haystack.components.extractors.image.llm_document_content_extractor",
    "haystack.components.extractors.llm_metadata_extractor",
    "haystack.components.retrievers.multi_query_embedding_retriever",
    "haystack.components.retrievers.multi_query_text_retriever",
    "haystack.components.retrievers.multi_retriever",
)
_lock = threading.RLock()
_installed = threading.Event()


class _Kind(Enum):
    MODEL = auto()
    RETRIEVER = auto()
    RANKER = auto()


def _kind(instance: object) -> _Kind | None:
    """What a component is, told by its sockets (they can differ between instances)."""
    # An object without sockets is not a component: it shares a base class with one.
    inputs: Sockets | None = getattr(instance, "__haystack_input__", None)
    outputs: Sockets | None = getattr(instance, "__haystack_output__", None)
    if isinstance(instance, NO_KIND) or inputs is None or outputs is None:
        return None
    if "replies" in outputs:
        return None if "replies" in inputs else _Kind.MODEL
    returned = outputs.get("documents")
    if returned is None or returned.type != list[Document]:
        return None
    name = type(instance).__name__
    query = "query" in inputs
    received = inputs.get("documents")
    if received is None:
        searches = "Retriever" in name or "WebSearch" in name
        return _Kind.RETRIEVER if query or "query_embedding" in inputs or searches else None
    ranks = query or "Ranker" in name
    return _Kind.RANKER if received.type == list[Document] and ranks else None


def _qualified_name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__name__}"


def _claims(span: CtxflowSpan, instance: object, kind: _Kind) -> bool:
    """Whether `span`, made by Haystack, is the span of this call of `instance`."""
    if span.covers is not None:
        return False
    if span.operation == "haystack.component.run":
        return span.component_type == _qualified_name(type(instance))
    return kind is _Kind.MODEL and span.operation in _MODEL_OPERATIONS


class _Call:
    """One call of a component that has a span to complete."""

    def __init__(self, span: CtxflowSpan, instance: object, kind: _Kind, direct: bool) -> None:
        self.span = span
        self.kind = kind
        self.direct = direct  # the span is ours: nobody else writes its input and output
        span.covers = instance
        span.fallback = _qualified_name(type(instance)) == _FALLBACK

    def start(self, arguments: Callable[[], dict[str, object]]) -> None:
        """Write what is known before the call; `arguments` are those of the component."""
        try:
            if self.kind is _Kind.MODEL:
                if self.direct:
                    self.span.set_content_tag("haystack.component.input", arguments())
                return
            kind = ToolKind.RETRIEVAL if self.kind is _Kind.RETRIEVER else ToolKind.RERANK
            self.span.raw.set_attribute(TOOL_KIND, kind.value)
            self.span.raw.set_attribute(CTXFLOW_TOOL_NAME, self.span.label or "")
            query = arguments().get("query")
            if query and self.span.tracer.content:
                self.span.raw.set_attribute(INPUT_VALUE, text_of(query))
        except Exception as exc:
            log_failure(exc)

    def done(self, result: object) -> None:
        """Write what the call returned."""
        try:
            if not isinstance(result, dict):
                return
            if self.kind is _Kind.MODEL:
                if self.direct:
                    self.span.set_content_tag("haystack.component.output", result)
            else:
                _write_documents(self.span, result.get("documents"))
        except Exception as exc:
            log_failure(exc)


def _write_documents(span: CtxflowSpan, documents: object) -> None:
    """The returned documents: their identity always, their text only with content on."""
    if not isinstance(documents, list):
        return
    items = [
        {
            "id": doc.id,
            "content": doc.content,
            # A score can be a numpy number, which OpenTelemetry would send as text.
            "score": float(doc.score) if isinstance(doc.score, Real) else None,
            "metadata": doc.meta,
        }
        for doc in documents
        if isinstance(doc, Document)
    ]
    for key, value in item_attributes(items).items():
        span.raw.set_attribute(key, value)
    for index, item in enumerate(items):
        prefix = f"retrieval.documents.{index}.document."
        for key in ("id", "score", "content") if span.tracer.content else ("id", "score"):
            if item[key] is not None and item[key] != "":
                span.raw.set_attribute(prefix + key, item[key])


_T = TypeVar("_T")


@contextlib.contextmanager
def _guarded(make: Callable[[], contextlib.AbstractContextManager[_T]]) -> Iterator[_T | None]:
    """The block of the context manager that `make` gives, or a bare block with None.

    Nothing of ours reaches the app: not a failure to make, enter or leave the context manager.
    What the block raises goes through unchanged."""
    manager = value = None
    try:
        manager = make()
        value = manager.__enter__()
    except Exception as exc:
        log_failure(exc)
        manager = None
    try:
        yield value
    except BaseException as error:
        try:
            if manager is not None:
                manager.__exit__(type(error), error, error.__traceback__)
        except Exception as failure:
            if failure is not error:
                log_failure(failure)
        raise
    else:
        try:
            if manager is not None:
                manager.__exit__(None, None, None)
        except Exception as exc:
            log_failure(exc)


@contextlib.contextmanager
def _call(instance: object, arguments: Callable[[], dict[str, object]]) -> Iterator[_Call | None]:
    """The span around one call of a component, if it needs work from us."""
    tracer = haystack_tracer.actual_tracer
    span = running_span()
    if not isinstance(tracer, CtxflowTracer) or (span is not None and span.covers is instance):
        yield None
        return
    if isinstance(instance, LLM):
        with llm_call():
            yield None
        return
    kind = _kind(instance)
    # A fallback generator is one model call, whatever it tries inside.
    if kind is _Kind.MODEL and span is not None and span.fallback:
        kind = None
    if kind is None:
        yield None
        return
    if span is not None and _claims(span, instance, kind):
        call = _Call(span, instance, kind, direct=False)
        call.start(arguments)
        yield call
        return
    with tracer.direct_call(type(instance), kind is _Kind.MODEL) as own:
        if not isinstance(own, CtxflowSpan):
            yield None
            return
        call = _Call(own, instance, kind, direct=True)
        call.start(arguments)
        yield call


def _arguments(
    method: Callable[..., object], args: tuple[object, ...], kwargs: dict[str, object]
) -> Callable[[], dict[str, object]]:
    """The arguments of a call by name, read only if a span needs them."""

    def read() -> dict[str, object]:
        try:
            bound = inspect.signature(method).bind(*args, **kwargs).arguments
        except TypeError:  # a wrong call: the method raises its own error
            return {}
        rest = bound.pop("kwargs", {})
        return {**bound, **rest}

    return read


def _wrap(method: Callable[_P, _R]) -> Callable[_P, _R]:
    @functools.wraps(method)
    def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _guarded(lambda: _call(args[0], _arguments(method, args, kwargs))) as call:
            result = method(*args, **kwargs)
            if call is not None:
                call.done(result)
            return result

    return run


def _wrap_async(method: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
    @functools.wraps(method)
    async def run_async(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _guarded(lambda: _call(args[0], _arguments(method, args, kwargs))) as call:
            result = await method(*args, **kwargs)
            if call is not None:
                call.done(result)
            return result

    return run_async


def _wrap_class(cls: type) -> None:
    """Wrap the `run` methods of `cls` and of its bases, each where it is defined, once."""
    with _lock:
        for klass in cls.__mro__:
            for name in ("run", "run_async"):
                method = vars(klass).get(name)
                # `functools.wraps` copies the marker to a function of the app: compare who has it.
                if not inspect.isfunction(method) or vars(method).get(_WRAPPED) is method:
                    continue
                is_async = inspect.iscoroutinefunction(method)
                wrapper = _wrap_async(method) if is_async else _wrap(method)
                # `inspect.getfullargspec` does not follow `__wrapped__`.
                vars(wrapper)["__signature__"] = inspect.signature(method)
                vars(wrapper)[_WRAPPED] = wrapper
                setattr(klass, name, wrapper)


def _on_instance(
    create: Callable[..., object],
    cls: object,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> object:
    """Around `ComponentMeta.__call__`: wrap the class of a component that is created."""
    instance = create(*args, **kwargs)
    try:
        _wrap_class(type(instance))
    except Exception as exc:
        log_failure(exc)
    return instance


class _ContextExecutor(ThreadPoolExecutor):
    """A thread pool whose tasks run in the OpenTelemetry context of who submits them."""

    def submit(self, fn: Callable[_P, _R], /, *args: _P.args, **kwargs: _P.kwargs) -> Future[_R]:
        """Submit `fn` with the current context."""
        submitted = context.get_current()

        def run() -> _R:
            token = context.attach(submitted)
            try:
                return fn(*args, **kwargs)
            finally:
                context.detach(token)

        return super().submit(run)


def _keep_context_in_threads(module: ModuleType) -> None:
    """Give `module` the pool that keeps the context, if it still uses the standard one."""
    try:
        attribute = ThreadPoolExecutor.__name__
        if getattr(module, attribute, None) is ThreadPoolExecutor:
            setattr(module, attribute, _ContextExecutor)
    except Exception as exc:  # a hook must not break the import of the app
        log_failure(exc)


def instrument_components() -> None:
    """Give spans to the components called directly; once per process."""
    with _lock:
        if _installed.is_set():
            return
        _installed.set()
        try:
            meta = type(SuperComponent)  # the metaclass of every component
            if meta is type or "__call__" not in vars(meta):
                raise AttributeError("no `__call__` on the metaclass of the components")
            wrapt.wrap_function_wrapper(meta, "__call__", _on_instance)
        except Exception:
            _log.warning(
                "ctxflow: this Haystack release has no known component hook: a component class "
                "defined from now on is not traced when the app calls it directly",
                exc_info=True,
            )
        try:
            registered = list(component.registry.values())
        except Exception as exc:
            log_failure(exc)
            registered = []
        for cls in registered:
            try:
                _wrap_class(cls)
            except Exception as exc:
                log_failure(exc)
        for name in _THREADED_MODULES:  # now if imported, else when the app imports it
            wrapt.register_post_import_hook(_keep_context_in_threads, name)
