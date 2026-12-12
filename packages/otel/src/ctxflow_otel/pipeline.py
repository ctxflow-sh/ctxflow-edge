"""`pipeline()` and `artifact()`: the pipeline mark, and the step span with artifacts (C8).

`pipeline(id)` opens no span: it marks the spans started in its block with `ctxflow.pipeline.id`
and, when there are, its name and its parent. With `step=` it opens the step span (kind INTERNAL):
it is named `step <name>`, declares its inputs when it starts and its outputs, with what each one
derives from, when it ends. Without an active span, a step starts a trace. The pipeline keys are
process-local by default; `propagate=True` also puts them in the baggage, as `conversation()` does
for the identity. An input or an output is a
plain value (text, integer, bytes) or an `artifact(kind, id, hash)`. The SDK hashes a plain value
that is too long or too large to be an id (`plain_value_id`); content never leaves.
"""

import logging
import re
from collections.abc import Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Final, Self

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
from opentelemetry import baggage, context
from opentelemetry.context import Context
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._scope import (
    AsyncScope,
    end_current_span,
    mark_active_span,
    mark_active_span_error,
    mark_error,
    start_current_span,
    warn_once,
    warn_unmarked,
)
from ctxflow_otel.identity import (
    _PIPELINE_CONTEXT_KEY,
    _PIPELINE_USE_KEY,
    MAX_VALUE_LENGTH,
    MarkUse,
    block_use,
    current_pipeline_mark,
)
from ctxflow_otel.ingest.common import content_hash, source_hash

__all__ = [
    "MAX_STEP_ITEMS",
    "Artifact",
    "PlainValue",
    "artifact",
    "pipeline",
    "plain_value_id",
    "step",
    "step_attributes",
]

_log = logging.getLogger(__name__)

_MARK_FIELDS: Final = 3  # `(id, name, parent)` of the pipeline context key

# Items per list of a step. A larger `max_items` (up to `LIST_ITEMS_LIMIT`, the limit of the
# receiver) is the caller's risk: a batch of spans over 5 MiB is refused as a whole.
MAX_STEP_ITEMS: Final = 2_000
LIST_ITEMS_LIMIT: Final = 10_000
MAX_ARTIFACT_ID_LENGTH: Final = 1024
_INT64_MIN: Final = -(2**63)
_INT64_MAX: Final = 2**63 - 1
_KIND: Final = re.compile(r"[a-z][a-z0-9_.-]{0,63}")

PlainValue = str | int | bytes | bytearray | memoryview

# Entry stack per execution context, as in `conversation`: concurrent tasks do not mix spans. A
# block without a step has no span.
_entries: ContextVar[tuple[tuple[Span | None, Token[Context], MarkUse | None], ...]] = ContextVar(
    "ctxflow_pipeline_entries"
)


def _check(name: str, value: object) -> str:
    """`value` if it is text of 1 to 256 characters without surrounding whitespace."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be text")
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty, without leading or trailing whitespace")
    if len(value) > MAX_VALUE_LENGTH:
        raise ValueError(f"{name} is longer than {MAX_VALUE_LENGTH} characters")
    return value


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
        self.outputs: dict[tuple[str, str], _Output] = {}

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
        seen = self.outputs.get(ref.key)
        if seen is None:
            self.outputs[ref.key] = _Output(ref, derived)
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
    outputs, cut = _outputs_attributes(list(ledger.outputs.values()), len(kept_inputs), max_items)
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


def _enclosing(ctx: Context) -> tuple[str | None, str | None, str | None]:
    """The `(id, name, parent)` of the pipeline around `ctx`: the enclosing block of this process,
    else the pipeline of the baggage (one that an upstream service sent)."""
    value = context.get_value(_PIPELINE_CONTEXT_KEY, ctx)
    if isinstance(value, tuple) and len(value) == _MARK_FIELDS:
        return value

    def text(key: str) -> str | None:
        item = baggage.get_baggage(key, ctx)
        return item if isinstance(item, str) else None

    return text(PIPELINE_ID), text(PIPELINE_NAME), text(PIPELINE_PARENT_ID)


class pipeline(AsyncScope):
    """Context manager (`with` or `async with`): marks the spans of the block with the pipeline.

    The mark is `ctxflow.pipeline.id` and, when there are, the name and the parent;
    `IdentityProcessor` copies it to every span that starts inside. Without `step` the block opens
    no span: it writes the mark on the span that is active at entry, unless that span already
    belongs to another pipeline (first mark wins), and logs one warning if it marked no span at
    all. An exception is recorded on the active span, if any. `attempt` and `inputs` are errors.
    With `step` it opens the span `step <step>` (kind INTERNAL, current inside), which takes
    `inputs` and `output(value, derived_from)`; `attempt` is `ctxflow.step.attempt`. A step is used
    once, starts a trace when no span is active, and marks an exception as an error.

    The parent is `parent`, else the enclosing block's id when it is another one (else the pipeline
    of incoming baggage); the same id reopens that pipeline. By default the keys are process-local
    and the outer pipeline keys leave the baggage inside. `propagate=True` also puts them in the
    baggage: plain headers to every service called, third parties too.
    """

    def __init__(  # noqa: PLR0913 - the public call of the helper
        self,
        pipeline_id: str,
        name: str | None = None,
        parent: str | None = None,
        *,
        step: str | None = None,
        inputs: Sequence[PlainValue | Artifact] = (),
        attempt: int | None = None,
        propagate: bool = False,
    ) -> None:
        """Check the arguments here, where the call is written."""
        self._id = _check("pipeline_id", pipeline_id)
        self._name = None if name is None else _check("name", name)
        self._parent = None if parent is None else _check("parent", parent)
        if self._parent == self._id:
            raise ValueError("parent must differ from pipeline_id")
        self._step = None if step is None else _check("step", step)
        if self._step is None and (attempt is not None or len(inputs) > 0):
            raise ValueError("inputs and attempt need a step")
        self._attempt = _check_attempt(attempt)
        self._ledger = _Ledger(inputs)
        self._propagate = propagate
        self._span: Span | None = None
        self._entered = False
        self._closed = False

    @property
    def span(self) -> Span:
        """The step span (inside the block); a pipeline without a step has none."""
        if self._step is None:
            raise RuntimeError("the pipeline has no span: it has no step")
        if self._span is None:
            raise RuntimeError("the pipeline has not started")
        return self._span

    def output(
        self,
        value: PlainValue | Artifact,
        derived_from: Sequence[PlainValue | Artifact] | None = None,
    ) -> None:
        """Declare an output of the step and the inputs it derives from (`None`: all of them)."""
        if self._step is None:
            raise ValueError("output: the pipeline has no step")
        if self._closed:
            raise ValueError("output: the step has ended")
        self._ledger.add_output(value, derived_from)

    def _mark(self, ctx: Context) -> tuple[str, str | None, str | None]:
        """The `(id, name, parent)` of this block, given the pipeline around it."""
        previous, previous_name, previous_parent = _enclosing(ctx)
        same = previous == self._id
        name = self._name if self._name is not None else previous_name if same else None
        parent = self._parent
        if parent is None:
            parent = previous_parent if same else previous
        return self._id, name, parent

    def __enter__(self) -> Self:
        """Make the mark current; with a step, also start its span and make it current."""
        if self._step is not None:
            if self._entered:
                raise RuntimeError("a step is used once")
            self._entered = True
        ctx = context.get_current()
        outer_id = _enclosing(ctx)[0]
        pipeline_id, name, parent = self._mark(ctx)
        ctx = context.set_value(_PIPELINE_CONTEXT_KEY, (pipeline_id, name, parent), ctx)
        if self._propagate:
            ctx = baggage.set_baggage(PIPELINE_ID, pipeline_id, ctx)
        else:
            # The block does not inherit the outer pipeline: its keys leave the baggage.
            ctx = baggage.remove_baggage(PIPELINE_ID, ctx)
        for key, value in ((PIPELINE_NAME, name), (PIPELINE_PARENT_ID, parent)):
            if self._propagate and value is not None:
                ctx = baggage.set_baggage(key, value, ctx)
            else:
                ctx = baggage.remove_baggage(key, ctx)
        local_id = current_pipeline_mark(context.get_current()).get(PIPELINE_ID)
        use = block_use(
            _PIPELINE_USE_KEY,
            local_id if isinstance(local_id, str) else None,
            pipeline_id,
            context.get_current(),
        )
        ctx = context.set_value(_PIPELINE_USE_KEY, use, ctx)
        if self._step is None:
            # The error of a block with no span goes to the active span, with the run on the event.
            self._error_event: dict[str, AttributeValue] = {PIPELINE_ID: pipeline_id}
            if name is not None:
                self._error_event[PIPELINE_NAME] = name
            if mark_active_span(PIPELINE_ID, pipeline_id, current_pipeline_mark(ctx), outer_id):
                use.used = True
            _entries.set((*_entries.get(()), (None, context.attach(ctx), use)))
            return self
        attributes: dict[str, AttributeValue] = {PIPELINE_ID: pipeline_id}
        attributes.update(
            {
                k: v
                for k, v in ((PIPELINE_NAME, name), (PIPELINE_PARENT_ID, parent))
                if v is not None
            }
        )
        attributes.update(_attributes(self._step, self._attempt, self._ledger, MAX_STEP_ITEMS))
        self._span, token = start_current_span(
            STEP_SPAN_FMT.format(name=self._step), attributes, ctx
        )
        _entries.set((*_entries.get(()), (self._span, token, None)))
        return self

    def __exit__(self, kind: object, exc: BaseException | None, trace_back: object) -> None:
        """Write the outputs, mark an error, end the span and restore the context."""
        *rest, (span, token, use) = _entries.get()
        _entries.set(tuple(rest))
        if span is None:
            context.detach(token)
            if exc is not None:
                mark_active_span_error(exc, self._error_event)
            if use is not None and not use.used:
                warn_unmarked("pipeline")
            return
        try:
            if self._step is not None:
                self._closed = True
                attrs = _attributes(self._step, self._attempt, self._ledger, MAX_STEP_ITEMS)
                if attrs.get(STEP_TRUNCATED):
                    _log.warning(
                        "step %s: a list reached %d items and the rest was left out",
                        self._step,
                        MAX_STEP_ITEMS,
                    )
                span.set_attributes({k: v for k, v in attrs.items() if k in _OUTPUT_KEYS})
            if exc is not None:
                mark_error(span, exc)
        finally:
            end_current_span(span, token)


def _valid_id(value: str | None) -> str | None:
    """`value` if it passes the check of a pipeline id, else None (an id of the baggage is not
    trusted: an upstream service wrote it)."""
    try:
        return None if value is None else _check("pipeline_id", value)
    except (TypeError, ValueError):
        return None


def _without_pipeline_baggage(ctx: Context) -> Context:
    """`ctx` without the pipeline keys of the baggage: a step of no run carries none."""
    for key in (PIPELINE_ID, PIPELINE_NAME, PIPELINE_PARENT_ID):
        ctx = baggage.remove_baggage(key, ctx)
    return ctx


class step(pipeline):  # noqa: N801
    """Context manager (`with` or `async with`): the step span `step <name>` of the pipeline around.

    The same span as `pipeline(<that id>, step=name, inputs=..., attempt=...)`, and the same
    `output(value, derived_from)`; the pipeline is the enclosing `pipeline()` block (or the
    pipeline of incoming baggage). Outside any pipeline the span is made anyway, with no
    `ctxflow.pipeline.*` keys, and one warning is logged: the step belongs to no run. The step does
    not inherit `propagate` from the pipeline around: pass `propagate=True` to put the pipeline
    keys in the baggage for the step.
    """

    def __init__(
        self,
        name: str,
        inputs: Sequence[PlainValue | Artifact] = (),
        *,
        attempt: int | None = None,
        propagate: bool = False,
    ) -> None:
        """Check the arguments here, where the call is written."""
        self._label = _check("name", name)
        # The pipeline id is not known yet: `__enter__` takes it from the pipeline around. The
        # placeholder only passes the check of the base class.
        super().__init__("-", step=self._label, inputs=inputs, attempt=attempt, propagate=propagate)

    def __enter__(self) -> Self:
        """Take the pipeline around, then start the span as `pipeline(..., step=...)` does."""
        current = context.get_current()
        outer_id = _valid_id(_enclosing(current)[0])
        if outer_id is not None:
            self._id = outer_id
            return super().__enter__()
        if self._entered:
            raise RuntimeError("a step is used once")
        self._entered = True
        warn_once(
            "step:no-pipeline",
            "ctxflow: step opened outside a pipeline: it belongs to no run because there is no "
            "pipeline id. Call it inside pipeline(<id>).",
        )
        attributes = _attributes(self._label, self._attempt, self._ledger, MAX_STEP_ITEMS)
        self._span, token = start_current_span(
            STEP_SPAN_FMT.format(name=self._label), attributes, _without_pipeline_baggage(current)
        )
        _entries.set((*_entries.get(()), (self._span, token, None)))
        return self
