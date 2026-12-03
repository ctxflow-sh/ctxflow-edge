"""`pipeline()`, `step()` and `artifact()`: named steps with artifacts in and out (C8).

`pipeline` puts the pipeline id (and its name and parent) in the baggage for a block, as
`conversation()` does for the identity. `step` is a span named `step <name>` that declares its
inputs when it starts and its outputs, with what each one derives from, when it ends. An input or
an output is a plain value (text, integer, bytes) or an `artifact(kind, id, hash)`. The SDK hashes a
plain value that is too long or too large to be an id (`plain_value_id`); content never leaves.
"""

import logging
import re
from collections.abc import Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass
from importlib.metadata import version
from types import TracebackType
from typing import Final, Protocol, Self, TypeVar

from ctxflow_semconv import (
    PIPELINE_ID,
    PIPELINE_NAME,
    PIPELINE_PARENT_ID,
    STEP_ATTEMPT,
    STEP_INPUT_BASIS,
    STEP_INPUT_HASHES,
    STEP_INPUT_IDS,
    STEP_INPUT_KINDS,
    STEP_NAME,
    STEP_OUTPUT_BASIS,
    STEP_OUTPUT_DERIVED_COUNTS,
    STEP_OUTPUT_DERIVED_FROM,
    STEP_OUTPUT_HASHES,
    STEP_OUTPUT_IDS,
    STEP_OUTPUT_KINDS,
    STEP_SPAN_FMT,
    STEP_TRUNCATED,
    ArtifactBasis,
)
from opentelemetry import baggage, context, trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from opentelemetry.util.types import AttributeValue

from ctxflow_otel.identity import MAX_VALUE_LENGTH
from ctxflow_otel.ingest.common import content_hash, source_hash

__all__ = [
    "MAX_STEP_ITEMS",
    "Artifact",
    "PlainValue",
    "Step",
    "artifact",
    "pipeline",
    "plain_value_id",
    "step",
    "step_attributes",
]

_log = logging.getLogger(__name__)

# Items per list of a step. A larger `max_items` (up to `LIST_ITEMS_LIMIT`, the limit of the
# receiver) is the caller's risk: a batch of spans over 5 MiB is refused as a whole.
MAX_STEP_ITEMS: Final = 2_000
LIST_ITEMS_LIMIT: Final = 10_000
MAX_ARTIFACT_ID_LENGTH: Final = 1024
_INT64_MIN: Final = -(2**63)
_INT64_MAX: Final = 2**63 - 1
_KIND: Final = re.compile(r"[a-z][a-z0-9_.-]{0,63}")

PlainValue = str | int | bytes | bytearray | memoryview

# Token stack per execution context, as in `conversation`: concurrent tasks do not mix tokens.
_tokens: ContextVar[tuple[Token[Context], ...]] = ContextVar("ctxflow_pipeline_tokens")


def _check(name: str, value: object) -> str:
    """`value` if it is text of 1 to 256 characters without surrounding whitespace."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be text")
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty, without leading or trailing whitespace")
    if len(value) > MAX_VALUE_LENGTH:
        raise ValueError(f"{name} is longer than {MAX_VALUE_LENGTH} characters")
    return value


class _Scope(Protocol):
    """A context manager that never blocks."""

    def __enter__(self) -> Self:
        """Open the scope."""
        ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the scope."""
        ...


_S = TypeVar("_S", bound=_Scope)


class _AsyncScope:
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


class pipeline(_AsyncScope):
    """Context manager: set `ctxflow.pipeline.id` (and name and parent) in the baggage.

    `IdentityProcessor` copies them to every span started inside, and the baggage propagator
    carries them to other services. Works with `with` and `async with`, nests and restores the
    previous context on exit; the same instance may be entered from concurrent tasks. Values are
    validated like `conversation()` does (non-empty, trimmed, at most 256 characters).

    The parent is `parent` if given, else the pipeline id of the enclosing block when it is
    another one, else none. The same id as the enclosing block reopens that pipeline: it keeps
    its parent and name unless they are passed. The name is kept only with the same id. It is a
    job name (low cardinality), never user text: it travels in the baggage.
    """

    def __init__(
        self, pipeline_id: str, name: str | None = None, parent: str | None = None
    ) -> None:
        """Check the arguments here, where the call is written."""
        self._id = _check("pipeline_id", pipeline_id)
        self._name = None if name is None else _check("name", name)
        self._parent = None if parent is None else _check("parent", parent)
        if self._parent == self._id:
            raise ValueError("parent must differ from pipeline_id")

    def _context(self) -> Context:
        ctx = context.get_current()
        previous = baggage.get_baggage(PIPELINE_ID, ctx)
        same = previous == self._id
        ctx = baggage.set_baggage(PIPELINE_ID, self._id, ctx)
        if self._name is not None:
            ctx = baggage.set_baggage(PIPELINE_NAME, self._name, ctx)
        elif not same:
            ctx = baggage.remove_baggage(PIPELINE_NAME, ctx)
        if self._parent is not None:
            return baggage.set_baggage(PIPELINE_PARENT_ID, self._parent, ctx)
        if same:
            return ctx
        if isinstance(previous, str):
            return baggage.set_baggage(PIPELINE_PARENT_ID, previous, ctx)
        return baggage.remove_baggage(PIPELINE_PARENT_ID, ctx)

    def __enter__(self) -> Self:
        """Put the pipeline in the baggage."""
        _tokens.set((*_tokens.get(()), context.attach(self._context())))
        return self

    def __exit__(self, *_: object) -> None:
        """Restore the baggage that was there before."""
        stack = _tokens.get()
        _tokens.set(stack[:-1])
        context.detach(stack[-1])


@dataclass(frozen=True)
class Artifact:
    """A thing a step takes or makes, declared by the application: its kind, id and version."""

    kind: str
    id: str
    hash: str | None = None

    def __post_init__(self) -> None:
        """Check the fields; build one with `artifact()` to also take an integer id."""
        if not isinstance(self.kind, str) or not _KIND.fullmatch(self.kind):
            raise ValueError("kind must match [a-z][a-z0-9_.-]{0,63}")
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("id must be non-empty text or an integer")
        if len(self.id) > MAX_ARTIFACT_ID_LENGTH:
            raise ValueError(f"id is longer than {MAX_ARTIFACT_ID_LENGTH} characters")
        if self.hash is not None and (
            not isinstance(self.hash, str) or not self.hash or len(self.hash) > MAX_VALUE_LENGTH
        ):
            raise ValueError(
                f"hash must be non-empty text of at most {MAX_VALUE_LENGTH} characters"
            )


def artifact(kind: str, id: str | int, hash: str | None = None) -> Artifact:
    """An artifact: `kind` (`[a-z][a-z0-9_.-]{0,63}`), `id` (text up to 1024 characters, or an int)
    and an optional `hash` (its version). A bad argument is an error that names it."""
    if isinstance(id, int) and not isinstance(id, bool):
        id = _int_id("id", id)
    return Artifact(kind, id if isinstance(id, str) else "", hash)


def _int_id(name: str, value: int) -> str:
    if not _INT64_MIN <= value <= _INT64_MAX:
        raise ValueError(f"{name} is an integer outside the int64 range")
    return str(value)


def _plain(value: object, name: str) -> tuple[str, str]:
    """The id and basis of a plain value; errors start with `name`."""
    if isinstance(value, bool) or value is None:
        raise TypeError(f"{name} must be text, an integer or bytes")
    if isinstance(value, int):
        return _int_id(name, value), ArtifactBasis.VALUE
    if isinstance(value, str):
        return _text_id(value, name)
    if isinstance(value, bytes | bytearray | memoryview):
        raw = bytes(value)
        if not raw:
            raise ValueError(f"{name} is empty bytes")
        return source_hash(raw), ArtifactBasis.VALUE_HASH
    raise TypeError(f"{name} must be text, an integer or bytes")


def _text_id(value: str, name: str) -> tuple[str, str]:
    if not value:
        raise ValueError(f"{name} is empty text")
    if len(value) <= MAX_VALUE_LENGTH:
        return value, ArtifactBasis.VALUE
    digest = content_hash(value)
    if digest is None:
        raise ValueError(f"{name} is text with nothing left after normalization")
    return digest, ArtifactBasis.VALUE_HASH


def plain_value_id(value: object) -> tuple[str, str]:
    """The `(id, basis)` of a value a step takes or makes: short text and ints are their own id,
    long text is its `content_hash`, bytes their `source_hash`; an Artifact keeps its id.
    Anything else is an error that starts with `value`."""
    if isinstance(value, Artifact):
        return value.id, ArtifactBasis.DECLARED
    return _plain(value, "value")


@dataclass(frozen=True)
class _Ref:
    """One input or output as a step lists it."""

    kind: str
    id: str
    hash: str
    basis: str

    @property
    def key(self) -> tuple[str, str]:
        """The identity inside a step."""
        return (self.kind, self.id)


@dataclass
class _Output:
    """An output and the input positions it derives from (`None`: all of them)."""

    ref: _Ref
    derived: list[int] | None


def _ref(value: object, name: str) -> _Ref:
    if isinstance(value, Artifact):
        return _Ref(value.kind, value.id, value.hash or "", ArtifactBasis.DECLARED)
    id_, basis = _plain(value, name)
    return _Ref("", id_, "", basis)


def _values(value: object, name: str) -> Sequence[object]:
    """`value` as a list of values: a sequence that is not text or bytes."""
    if isinstance(value, str | bytes | bytearray | memoryview) or not isinstance(value, Sequence):
        raise TypeError(f"{name} must be a list")
    return value


class _Ledger:
    """The inputs of a step and the outputs declared so far, with the rules of identity."""

    def __init__(self, inputs: object) -> None:
        self.inputs: list[_Ref] = []
        self._positions: dict[tuple[str, str], int] = {}
        for value in _values(inputs, "inputs"):
            ref = _ref(value, "inputs")
            seen = self._positions.get(ref.key)
            if seen is None:
                self._positions[ref.key] = len(self.inputs)
                self.inputs.append(ref)
            elif self.inputs[seen].hash != ref.hash:
                raise ValueError("inputs has the same artifact twice with another hash")
        self.outputs: list[_Output] = []
        self._outputs: dict[tuple[str, str], _Output] = {}

    def _derived(self, derived_from: object) -> list[int] | None:
        if derived_from is None:
            return None
        values = _values(derived_from, "derived_from")
        if not values:
            raise ValueError("derived_from is empty: pass None to derive from every input")
        positions: list[int] = []
        for value in values:
            ref = _ref(value, "derived_from")
            if ref.key not in self._positions:
                raise ValueError("derived_from names a value that is not an input of the step")
            if (position := self._positions[ref.key]) not in positions:
                positions.append(position)
        return positions

    def add_output(self, value: object, derived_from: object = None) -> None:
        """Declare an output. A repeated output merges its derivation into the first one."""
        ref = _ref(value, "value")
        derived = self._derived(derived_from)
        seen = self._outputs.get(ref.key)
        if seen is None:
            self._outputs[ref.key] = _Output(ref, derived)
            self.outputs.append(self._outputs[ref.key])
            return
        if seen.ref.hash != ref.hash:
            raise ValueError("value is the same artifact as an output with another hash")
        if seen.derived is None or derived is None:
            seen.derived = None
        else:
            seen.derived += [p for p in derived if p not in seen.derived]


def _lists(prefix: str, refs: Sequence[_Ref]) -> dict[str, AttributeValue]:
    """The parallel lists of inputs or outputs; none for an empty list."""
    if not refs:
        return {}
    keys = {
        "input": (STEP_INPUT_IDS, STEP_INPUT_KINDS, STEP_INPUT_HASHES, STEP_INPUT_BASIS),
        "output": (STEP_OUTPUT_IDS, STEP_OUTPUT_KINDS, STEP_OUTPUT_HASHES, STEP_OUTPUT_BASIS),
    }[prefix]
    attrs: dict[str, AttributeValue] = {keys[0]: [r.id for r in refs]}
    if any(r.kind for r in refs):
        attrs[keys[1]] = [r.kind for r in refs]
    if any(r.hash for r in refs):
        attrs[keys[2]] = [r.hash for r in refs]
    attrs[keys[3]] = [str(r.basis) for r in refs]
    return attrs


def _fits(output: _Output, kept: Sequence[_Output], inputs: int, max_items: int) -> bool:
    """Whether the output and its whole explicit derivation fit in the lists."""
    derived = output.derived or []
    used = sum(len(o.derived or ()) for o in kept)
    return (
        len(kept) < max_items
        and used + len(derived) <= max_items
        and all(p < inputs for p in derived)
    )


def _outputs_attributes(
    outputs: Sequence[_Output], inputs: int, max_items: int
) -> tuple[dict[str, AttributeValue], bool]:
    """The output lists and the derivation, and whether something was left out."""
    kept: list[_Output] = []
    for output in outputs:
        if not _fits(output, kept, inputs, max_items):
            break
        kept.append(output)
    attrs = _lists("output", [o.ref for o in kept])
    counts = [len(o.derived or ()) for o in kept]
    if any(counts):
        attrs[STEP_OUTPUT_DERIVED_COUNTS] = counts
        attrs[STEP_OUTPUT_DERIVED_FROM] = [p for o in kept for p in o.derived or ()]
    return attrs, len(kept) < len(outputs)


def _attributes(
    name: str, attempt: int | None, ledger: _Ledger, max_items: int
) -> dict[str, AttributeValue]:
    attrs: dict[str, AttributeValue] = {STEP_NAME: name}
    if attempt is not None:
        attrs[STEP_ATTEMPT] = attempt
    kept_inputs = ledger.inputs[:max_items]
    attrs.update(_lists("input", kept_inputs))
    outputs, cut = _outputs_attributes(ledger.outputs, len(kept_inputs), max_items)
    attrs.update(outputs)
    if cut or len(ledger.inputs) > max_items:
        attrs[STEP_TRUNCATED] = True
    return attrs


def _check_attempt(attempt: object) -> int | None:
    if attempt is None:
        return None
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("attempt must be an integer >= 1")
    if attempt > _INT64_MAX:
        raise ValueError("attempt is an integer outside the int64 range")
    return attempt


def _check_max_items(max_items: object) -> int:
    if isinstance(max_items, bool) or not isinstance(max_items, int):
        raise TypeError("max_items must be an integer")
    if not 1 <= max_items <= LIST_ITEMS_LIMIT:
        raise ValueError(f"max_items must be between 1 and {LIST_ITEMS_LIMIT}")
    return max_items


def step_attributes(
    name: str,
    inputs: Sequence[PlainValue | Artifact],
    outputs: Sequence[tuple[PlainValue | Artifact, Sequence[PlainValue | Artifact] | None]],
    *,
    attempt: int | None = None,
    max_items: int = MAX_STEP_ITEMS,
) -> dict[str, AttributeValue]:
    """The C8 attributes of a step: `inputs` and `outputs` as `(value, derived_from)` pairs, pure.

    `derived_from` is `None` (all inputs) or a non-empty list of inputs. A list over `max_items`
    is cut and `ctxflow.step.truncated` set; an output goes with its whole derivation or not at
    all. A bad value is an error that starts with the argument name."""
    ledger = _Ledger(inputs)
    for value, derived_from in outputs:
        ledger.add_output(value, derived_from)
    return _attributes(
        _check("name", name), _check_attempt(attempt), ledger, _check_max_items(max_items)
    )


_OUTPUT_KEYS: Final = frozenset(
    {
        STEP_OUTPUT_IDS,
        STEP_OUTPUT_KINDS,
        STEP_OUTPUT_HASHES,
        STEP_OUTPUT_BASIS,
        STEP_OUTPUT_DERIVED_COUNTS,
        STEP_OUTPUT_DERIVED_FROM,
        STEP_TRUNCATED,
    }
)


class Step(_AsyncScope):
    """A running step: a context manager (`with` or `async with`) that is the span `step <name>`.

    Inputs go on the span when it starts. Outputs (`output()`) and what they derive from go on it
    when it ends, also with an error. An exception in the block marks the span as an error (the
    message is the description), records it and propagates. Use it once. `attempt` (an integer
    from 1) is written only if you pass it: the SDK does not count retries. A bad argument is an
    error where `step()` is called. A repeated input or output keeps its first position.
    """

    def __init__(
        self, name: str, inputs: Sequence[PlainValue | Artifact], attempt: int | None
    ) -> None:
        """Check the arguments here, where the call is written."""
        self._name = _check("name", name)
        self._attempt = _check_attempt(attempt)
        self._ledger = _Ledger(inputs)
        self._span: Span | None = None
        self._token: object = None
        self._entered = False
        self._closed = False

    @property
    def span(self) -> Span:
        """The span of the step (inside the block)."""
        if self._span is None:
            raise RuntimeError("the step has not started")
        return self._span

    def output(
        self,
        value: PlainValue | Artifact,
        derived_from: Sequence[PlainValue | Artifact] | None = None,
    ) -> None:
        """Declare an output of the step and the inputs it derives from (`None`: all of them)."""
        if self._closed:
            raise ValueError("output: the step has ended")
        self._ledger.add_output(value, derived_from)

    def __enter__(self) -> Self:
        """Start the span with the inputs and make it the current one."""
        if self._entered:
            raise RuntimeError("a step is used once")
        self._entered = True
        tracer = trace.get_tracer("ctxflow_otel", version("ctxflow-otel"))
        self._span = tracer.start_span(
            STEP_SPAN_FMT.format(name=self._name),
            kind=SpanKind.INTERNAL,
            attributes=_attributes(self._name, self._attempt, self._ledger, MAX_STEP_ITEMS),
            record_exception=False,
            set_status_on_exception=False,
        )
        self._token = context.attach(trace.set_span_in_context(self._span))
        return self

    def __exit__(self, kind: object, exc: BaseException | None, trace_back: object) -> None:
        """Write the outputs, mark an error, end the span and restore the context."""
        span = self.span
        self._closed = True
        attrs = _attributes(self._name, self._attempt, self._ledger, MAX_STEP_ITEMS)
        if attrs.get(STEP_TRUNCATED):
            _log.warning(
                "step %s: a list reached %d items and the rest was left out",
                self._name,
                MAX_STEP_ITEMS,
            )
        span.set_attributes({k: v for k, v in attrs.items() if k in _OUTPUT_KEYS})
        if exc is not None:
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            span.record_exception(exc)
        if isinstance(self._token, Token):
            context.detach(self._token)
        span.end()


def step(
    name: str,
    inputs: Sequence[PlainValue | Artifact] = (),
    *,
    attempt: int | None = None,
) -> Step:
    """A step called `name`: `with step(...) as s:` or `async with`; see `Step`."""
    return Step(name, inputs, attempt)
