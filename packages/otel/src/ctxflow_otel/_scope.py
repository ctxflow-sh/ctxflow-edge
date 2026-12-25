"""Shared parts of the span scopes (`conversation`, `pipeline`, `agent_turn`)."""

import functools
import inspect
import logging
import os
import threading
from collections.abc import Awaitable, Callable, Mapping
from contextvars import Token
from types import TracebackType
from typing import ParamSpec, Protocol, Self, TypeVar, overload
from weakref import WeakKeyDictionary

from opentelemetry import context, trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from opentelemetry.util.types import Attributes, AttributeValue

from ctxflow_otel._version import dist_version
from ctxflow_otel.identity import MAX_VALUE_LENGTH

_log = logging.getLogger(__name__)


class _Scope(Protocol):
    """A context manager that never blocks."""

    def __enter__(self) -> Self:
        """Open the scope."""
        ...

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Close the scope."""
        ...


_S = TypeVar("_S", bound=_Scope)


class AsyncScope:
    """The `async with` form of a scope whose `__enter__` and `__exit__` do not block."""

    async def __aenter__(self: _S) -> _S:
        """Open the scope."""
        return self.__enter__()

    async def __aexit__(
        self: _S,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Close the scope."""
        self.__exit__(kind, error, trace_back)


_P = ParamSpec("_P")
_R = TypeVar("_R")
_C = TypeVar("_C", bound=_Scope)


class CallScope(AsyncScope):
    """A scope that is also the decorator of a sync or async function (`_decorate`)."""

    @overload
    def __call__(self, fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]: ...

    @overload
    def __call__(self, fn: Callable[_P, _R]) -> Callable[_P, _R]: ...

    def __call__(self, fn: Callable[_P, object]) -> Callable[_P, object]:
        """Decorate `fn`: each call runs inside its own span."""
        return self._decorate(fn)

    def _decorate(self, fn: Callable[_P, object]) -> Callable[_P, object]:
        raise NotImplementedError


def wrap_calls(
    fn: Callable[_P, object],
    helper: str,
    open_scope: Callable[[tuple[object, ...], Mapping[str, object]], _C],
    returned: Callable[[_C, object], None] | None = None,
) -> Callable[_P, object]:
    """`fn` with each call inside the scope that `open_scope(args, kwargs)` gives; `returned` sees
    what the call returns. `TypeError` for a function whose span would end before the work does: a
    generator, an async generator or an object with an async `__call__`."""
    call = fn if inspect.isroutine(fn) else type(fn).__call__
    if (
        inspect.isgeneratorfunction(call)
        or inspect.isasyncgenfunction(call)
        or (call is not fn and inspect.iscoroutinefunction(call))
    ):
        raise TypeError(f"{helper}() decorates plain sync or async functions only")
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: _P.args, **kwargs: _P.kwargs) -> object:
            with open_scope(args, kwargs) as scope:
                result = await fn(*args, **kwargs)
                if returned is not None:
                    returned(scope, result)
                return result

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> object:
        with open_scope(args, kwargs) as scope:
            result = fn(*args, **kwargs)
            if returned is not None:
                returned(scope, result)
            return result

    return wrapper


def start_current_span(
    name: str, attributes: Attributes, parent_context: Context | None = None
) -> tuple[Span, Token[Context]]:
    """Start an internal span (errors are marked by the caller) and make it the current one.

    The span is a child of the span in `parent_context` (default: the current context), and the
    context that becomes current is `parent_context` with the new span in it."""
    tracer = trace.get_tracer("ctxflow_otel", dist_version("ctxflow-otel"))
    span = tracer.start_span(
        name,
        kind=SpanKind.INTERNAL,
        context=parent_context,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    )
    return span, context.attach(trace.set_span_in_context(span, parent_context))


def end_current_span(span: Span, token: Token[Context]) -> None:
    """Restore the context that was current before `start_current_span` and end the span."""
    context.detach(token)
    span.end()


def mark_active_span_error(exc: BaseException, event_attributes: Attributes | None = None) -> None:
    """Record `exc` on the active span if it records; `event_attributes` go on the event only."""
    span = trace.get_current_span()
    if span.is_recording():
        mark_error(span, exc, event_attributes)


def mark_error(span: Span, exc: BaseException, event_attributes: Attributes | None = None) -> None:
    """Record `exc` on the span and set its status to ERROR (the message is the description)."""
    span.set_status(Status(StatusCode.ERROR, str(exc)))
    span.record_exception(exc, attributes=event_attributes)


def check_text(name: str, value: object) -> str:
    """`value` if it is text of 1 to 256 characters without surrounding whitespace, else an error
    that names the argument (`TypeError` for a non-string, `ValueError` for the rest)."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be text")
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty, without leading or trailing whitespace")
    if len(value) > MAX_VALUE_LENGTH:
        raise ValueError(f"{name} is longer than {MAX_VALUE_LENGTH} characters")
    return value


def error_type(exc: BaseException) -> str:
    """The class of `exc` as `module.Name` (bare name for built-ins and classes of a script)."""
    cls = type(exc)
    if cls.__module__ in ("builtins", "__main__"):
        return cls.__qualname__
    return f"{cls.__module__}.{cls.__qualname__}"


def record_failure(span: Span, exc: BaseException, timestamp: int | None = None) -> None:
    """Mark `span` as failed by `exc`: `error.type`, the exception event and the ERROR status.
    `timestamp` is the time of the event, for a span that is written after the failure."""
    span.set_attribute("error.type", error_type(exc))
    span.record_exception(exc, timestamp=timestamp)
    span.set_status(Status(StatusCode.ERROR, str(exc)))


_owners: dict[str, WeakKeyDictionary[Span, str]] = {}
_warned: set[str] = set()
_lock = threading.Lock()


def _reset_lock() -> None:
    """In the child of a fork: the thread that held the lock is not there to release it."""
    global _lock  # noqa: PLW0603 - one lock per process
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_lock)


def mark_active_span(
    kind: str, owner: str, attributes: Mapping[str, AttributeValue], enclosing: str | None = None
) -> bool:
    """Write `attributes` on the active span if it records and no other set of `kind` owns it.

    First mark wins: nothing is written when `enclosing` (the id of the block around the call) is
    another id, or when this function already marked the span for another `owner` of the same
    `kind`. The same `owner` writes again. Returns whether a span was active (it may be one that
    does not record, for example sampled out), written or not."""
    span = trace.get_current_span()
    if not span.get_span_context().is_valid:
        return False
    if not span.is_recording():
        return True
    with _lock:
        owners = _owners.setdefault(kind, WeakKeyDictionary())
        if (enclosing is None or enclosing == owner) and owners.get(span, owner) == owner:
            owners[span] = owner
            span.set_attributes(attributes)
    return True


def warn_once(key: str, message: str) -> None:
    """Log `message` as a warning, once per `key` and process."""
    with _lock:
        if key in _warned:
            return
        _warned.add(key)
    _log.warning("%s", message)


def warn_unmarked(helper: str) -> None:
    """Log one warning per `helper` and process: its block marked no span."""
    warn_once(
        f"unmarked:{helper}",
        f"ctxflow: {helper} marked no span: no span was active when it started and none started "
        "inside it. Call it where a span is active, or open a span inside the block.",
    )
