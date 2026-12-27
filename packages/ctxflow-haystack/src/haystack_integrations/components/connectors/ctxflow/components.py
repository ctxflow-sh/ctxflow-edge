"""Spans for the components of a Haystack app, also the ones called directly.

Haystack traces what a pipeline or an agent runs, not a component that the app calls. So the
`run` methods of the component classes are wrapped: a model, a retriever or a ranker gets a span,
unless Haystack already made one for this call. The wrapper also adds the returned items to the
span of a retriever or a ranker, whoever made it.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import inspect
import logging
import threading
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from enum import Enum, auto
from typing import ParamSpec, TypeVar

import wrapt
from ctxflow_otel.items import item_attributes
from ctxflow_semconv import CTXFLOW_TOOL_NAME, TOOL_KIND, ToolKind
from haystack import Document, component
from haystack.components.generators.chat.llm import LLM
from haystack.core.component.component import ComponentMeta
from haystack.core.component.sockets import Sockets
from haystack.tracing.tracer import tracer as haystack_tracer
from haystack_integrations.components.connectors.ctxflow.attributes import INPUT_VALUE, text_of
from haystack_integrations.components.connectors.ctxflow.tracer import (
    SUPER_COMPONENT,
    CtxflowSpan,
    CtxflowTracer,
    llm_call,
    log_failure,
    running_span,
)
from opentelemetry import context

__all__ = ["instrument_components"]

_log = logging.getLogger(__name__)
_P = ParamSpec("_P")
_R = TypeVar("_R")
_WRAPPED = "__ctxflow_wrapped__"
_FALLBACK = "haystack.components.generators.chat.fallback.FallbackChatGenerator"
_MODEL_OPERATIONS = ("haystack.agent.step.llm", "haystack.chat_generator.run")
# The Haystack modules whose worker threads run components without the caller's context.
_THREADED_MODULES = (
    "haystack.components.evaluators.llm_evaluator",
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
    if isinstance(instance, SUPER_COMPONENT):  # its pipeline gives the spans
        return None
    inputs: Sockets = getattr(instance, "__haystack_input__")  # noqa: B009 - set by Haystack
    outputs: Sockets = getattr(instance, "__haystack_output__")  # noqa: B009 - set by Haystack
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
    found = [doc for doc in documents if isinstance(doc, Document)]
    items = [
        {"id": doc.id, "content": doc.content, "score": doc.score, "metadata": doc.meta}
        for doc in found
    ]
    for key, value in item_attributes(items).items():
        span.raw.set_attribute(key, value)
    for index, doc in enumerate(found):
        prefix = f"retrieval.documents.{index}.document."
        span.raw.set_attribute(prefix + "id", doc.id)
        if doc.score is not None:
            span.raw.set_attribute(prefix + "score", doc.score)
        if doc.content and span.tracer.content:
            span.raw.set_attribute(prefix + "content", doc.content)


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
    kind: _Kind | None = None
    try:
        kind = _kind(instance)
    except Exception as exc:
        log_failure(exc)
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
        with _call(args[0], _arguments(method, args, kwargs)) as call:
            result = method(*args, **kwargs)
            if call is not None:
                call.done(result)
            return result

    return run


def _wrap_async(method: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
    @functools.wraps(method)
    async def run_async(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _call(args[0], _arguments(method, args, kwargs)) as call:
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
                if not inspect.isfunction(method) or _WRAPPED in vars(method):
                    continue
                is_async = inspect.iscoroutinefunction(method)
                wrapper = _wrap_async(method) if is_async else _wrap(method)
                vars(wrapper)[_WRAPPED] = True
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


def _keep_context_in_threads() -> None:
    attribute = ThreadPoolExecutor.__name__
    for name in _THREADED_MODULES:
        try:
            module = importlib.import_module(name)
            if getattr(module, attribute, None) is ThreadPoolExecutor:
                setattr(module, attribute, _ContextExecutor)
        except Exception:  # not in this release, or one of its libraries is missing
            _log.debug("ctxflow: %s keeps its thread pool", name, exc_info=True)


def instrument_components() -> None:
    """Give spans to the components called directly; once per process."""
    with _lock:
        if _installed.is_set():
            return
        _installed.set()
        try:
            registered = list(component.registry.values())
            if "__call__" not in vars(ComponentMeta):
                raise AttributeError("ComponentMeta.__call__")
            wrapt.wrap_function_wrapper(
                ComponentMeta.__module__, f"{ComponentMeta.__name__}.__call__", _on_instance
            )
        except Exception:
            _log.warning(
                "ctxflow: this Haystack release has no known component hook: components that the "
                "app calls directly are not traced",
                exc_info=True,
            )
            return
        for cls in registered:
            try:
                _wrap_class(cls)
            except Exception as exc:
                log_failure(exc)
        _keep_context_in_threads()
