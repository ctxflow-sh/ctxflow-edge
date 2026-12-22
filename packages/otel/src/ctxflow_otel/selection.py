"""`selection()`: mark a step that receives items and passes on only some of them.

A reranker, a decision model, a filter or a cut to a token budget: any step of the application.
It works as a context manager (`with` or `async with`) and as a decorator of a sync or async
function. The span is `retrieval.select`: what the step received and what it kept, as ids, text
hashes, scores and source keys. The text of an item is read to hash it and is never written.
"""

import inspect
import json
import math
from collections.abc import Callable, Mapping, Sequence
from contextvars import Token
from dataclasses import dataclass
from numbers import Real
from types import TracebackType
from typing import Final, ParamSpec, Self, TypeGuard

from ctxflow_semconv import (
    CHUNKER_VERSION,
    DATA_SOURCE,
    EMBED_MODEL,
    RETRIEVAL_ITEM_HASHES,
    RETRIEVAL_ITEM_IDS,
    RETRIEVAL_ITEM_METADATA,
    RETRIEVAL_ITEM_SCORES,
    RETRIEVAL_ITEM_VERIFIABLE,
    RETRIEVAL_SELECT_SPAN,
    SELECTION_INPUT_HASHES,
    SELECTION_INPUT_IDS,
    SELECTION_INPUT_METADATA,
    SELECTION_INPUT_SCORES,
    SELECTION_NAME,
    SELECTION_REASON,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
    TOOL_KIND,
    ToolKind,
)
from opentelemetry.context import Context
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._scope import (
    CallScope,
    check_text,
    end_current_span,
    record_failure,
    start_current_span,
    warn_once,
    wrap_calls,
)
from ctxflow_otel.identity import MAX_VALUE_LENGTH
from ctxflow_otel.text import as_id, text_hash

__all__ = ["selection"]

_P = ParamSpec("_P")

_ID_NAMES: Final = ("node_id", "id_", "id")
_TEXT_NAMES: Final = ("text", "content", "page_content")
_SOURCE_KEYS: Final = (SOURCE_ID, SOURCE_VERSION, SOURCE_HASH, CHUNKER_VERSION, EMBED_MODEL)
_METHOD_OWNERS: Final = ("self", "cls")

_MISSING: Final = object()

_Key = Callable[[object], object]


@dataclass(frozen=True, slots=True)
class _Item:
    """What leaves of one item: no text."""

    id: str
    hash: str
    score: float | None
    metadata: dict[str, str]


def _field(item: object, name: str) -> object:
    """The key `name` of a mapping or the attribute `name` of an object; None if it cannot be
    read (some libraries raise from a property, for example the text of an image node)."""
    try:
        if isinstance(item, Mapping):
            return item.get(name)
        return getattr(item, name, None)
    except Exception:
        return None


def _has_field(item: object, name: str) -> bool:
    if isinstance(item, Mapping):
        return name in item
    if inspect.getattr_static(item, name, _MISSING) is not _MISSING:
        return True
    return _field(item, name) is not None


def _is_bare(item: object) -> TypeGuard[str | int]:
    """A string or an integer on its own (not a boolean)."""
    return isinstance(item, str | int) and not isinstance(item, bool)


def _is_item(item: object) -> bool:
    """A plain id, or something with an id or a text."""
    if _is_bare(item):
        return True
    return any(_has_field(item, name) for name in (*_ID_NAMES, *_TEXT_NAMES))


def _node(item: object) -> object:
    """The node of a `{node, score}` wrapper (a LlamaIndex `NodeWithScore`), else `item`."""
    if _has_field(item, "node") and _has_field(item, "score"):
        node = _field(item, "node")
        if node is not None and not _is_bare(node) and _is_item(node):
            return node
    return item


def _is_text(value: object) -> bool:
    """A string that cannot be an id: it has a line break or is longer than an id can be."""
    if not isinstance(value, str) or not value:
        return False
    return len(value) > MAX_VALUE_LENGTH or value.splitlines() != [value]


def _score(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _source_keys(metadata: object) -> dict[str, str]:
    if not isinstance(metadata, Mapping):
        return {}
    values = ((key, metadata.get(key)) for key in _SOURCE_KEYS)
    return {key: value for key, value in values if isinstance(value, str) and value}


def _describe(item: object, key: _Key | None) -> _Item:
    """The `_Item` of one item; `TypeError` if it is not an item."""
    node = _node(item)
    if item is None or (key is None and not _is_item(node)):
        raise TypeError("not an item")
    if key is not None:
        item_id = as_id(key(item))
    elif _is_text(item):
        warn_once(
            "selection:text",
            "ctxflow: selection got a text where an id goes: only its hash is sent. Pass key= to "
            "give each text its id.",
        )
        item_id = ""
    elif _is_bare(item):
        item_id = as_id(item)
    else:
        item_id = next(filter(None, (as_id(_field(node, n)) for n in _ID_NAMES)), "")
    texts = (item if _is_text(item) else None, *(_field(node, n) for n in _TEXT_NAMES))
    text = next((t for t in texts if isinstance(t, str) and t.strip()), "")
    return _Item(
        item_id,
        text_hash(text) or "",
        _score(_field(item, "score")),
        _source_keys(_field(node, "metadata")),
    )


def _describe_all(items: object, describe: Callable[[object], _Item]) -> list[_Item] | None:
    """The items of a list or a tuple; None if `items` is not one, or an entry is not an item."""
    if not isinstance(items, list | tuple):
        return None
    try:
        return [describe(item) for item in items]
    except Exception:  # also a `key` of the user that fails: it must not break the user's code
        return None


def _lists(
    items: list[_Item], ids: str, hashes: str, scores: str, metadata: str
) -> dict[str, AttributeValue]:
    """The parallel lists of `items` under these four keys.

    Scores are written only when every item has one: a list of doubles cannot have gaps.
    """
    attrs: dict[str, AttributeValue] = {
        ids: [i.id for i in items],
        hashes: [i.hash for i in items],
    }
    numbers = [i.score for i in items if i.score is not None]
    if numbers and len(numbers) == len(items):
        attrs[scores] = numbers
    attrs[metadata] = [json.dumps(i.metadata, separators=(",", ":")) for i in items]
    return attrs


def _kept_attributes(items: list[_Item]) -> dict[str, AttributeValue]:
    attrs = _lists(
        items,
        RETRIEVAL_ITEM_IDS,
        RETRIEVAL_ITEM_HASHES,
        RETRIEVAL_ITEM_SCORES,
        RETRIEVAL_ITEM_METADATA,
    )
    attrs[RETRIEVAL_ITEM_VERIFIABLE] = [bool(i.id) or bool(i.hash) for i in items]
    return attrs


def _received_reader(
    fn: Callable[..., object], name: str | None
) -> Callable[[tuple[object, ...], Mapping[str, object]], object]:
    """A function that takes the received items out of the arguments of a call of `fn`: the
    parameter `name`, else the first one that is not `self` / `cls`."""
    try:
        signature = inspect.signature(fn)
    except ValueError:  # some built-ins have no signature
        if name is not None:
            raise
        return lambda args, _kwargs: args[0] if args else None
    parameters = list(signature.parameters.values())
    if name is None:
        if parameters and parameters[0].name in _METHOD_OWNERS:
            parameters = parameters[1:]
        if not parameters:
            raise TypeError("selection() needs a function that receives the items")
        parameter = parameters[0]
    elif name in signature.parameters:
        parameter = signature.parameters[name]
    else:
        raise ValueError(f"items: the function has no parameter {name!r}")
    # `def f(*args)`: the first argument, unless the caller named the whole `*` parameter.
    first_of_rest = name is None and parameter.kind is inspect.Parameter.VAR_POSITIONAL

    def read(args: tuple[object, ...], kwargs: Mapping[str, object]) -> object:
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:  # a wrong call: the function raises its own error
            return None
        bound.apply_defaults()
        value = bound.arguments.get(parameter.name)
        if first_of_rest and isinstance(value, tuple):
            return value[0] if value else None
        return value

    return read


class selection(CallScope):
    """The span `retrieval.select`: a step that receives items and passes on only some of them.

    What it received goes in `ctxflow.selection.input_*`, what it kept in
    `ctxflow.retrieval.item_*`: ids, text hashes, scores and source keys (`key(item)` gives the
    id; `source` says the items are records of a data source). As a decorator, the step received
    the first argument (not `self` / `cls`; `items="name"` names another one) and kept what the
    function returns. As a context manager, used once, pass `items` and call `keep()`.

    Unknown kept items (no `keep()`, or not a list of items) leave no `item_ids` and one warning;
    an empty list means that nothing was kept. An exception propagates as in `tool()`.
    """

    def __init__(
        self,
        name: str,
        reason: str | None = None,
        *,
        items: str | Sequence[object] | None = None,
        source: str | None = None,
        key: Callable[[object], object] | None = None,
    ) -> None:
        """Check the arguments here, where the call is written."""
        self._name = check_text("name", name)
        self._reason = None if reason is None else check_text("reason", reason)
        self._source = None if source is None else check_text("source", source)
        if key is not None and not callable(key):
            raise TypeError("key must be callable")
        self._key = key
        self._items = items
        self._kept: list[_Item] = []
        # What was received, to complete an id that `keep()` gets on its own: by id, and by the
        # value itself for a bare string or number (with `key` it is not the id).
        self._by_id: dict[str, _Item] = {}
        self._by_value: dict[object, _Item] = {}
        self._declared = False
        self._unknown = False
        self._span: Span | None = None
        self._token: Token[Context] | None = None

    def keep(self, items: object) -> None:
        """Declare what the step kept: a list or a tuple of items or ids. Calls add up.

        An id on its own that the step received takes the hash, score and metadata of that item.
        `[]` says that it kept nothing. It never raises: a value that is not a list of items
        makes what was kept unknown, with one warning.
        """
        if self._span is None or self._token is None:
            warn_once(
                "selection:closed",
                f"ctxflow: selection {self._name!r}: keep() outside the block was ignored",
            )
            return
        described = _describe_all(items, self._describe_kept)
        if described is None:
            self._unknown = True
            return
        self._declared = True
        self._kept += described

    def _describe_kept(self, item: object) -> _Item:
        if not _is_bare(item):
            return _describe(item, self._key)
        received = self._by_id.get(as_id(item)) or self._by_value.get(item)
        return received or _describe(item, None)  # as it is: `key` is for items, not for ids

    def __enter__(self) -> Self:
        """Start the span, with what the step received, and make it the current one."""
        if self._span is not None:
            raise RuntimeError("a selection span is used once")
        if isinstance(self._items, str):
            raise TypeError("items names a parameter only when selection() is a decorator")
        attributes: dict[str, AttributeValue] = {
            TOOL_KIND: ToolKind.SELECT.value,
            SELECTION_NAME: self._name,
        }
        if self._reason is not None:
            attributes[SELECTION_REASON] = self._reason
        if self._source is not None:
            attributes[DATA_SOURCE] = self._source
        if self._items is not None:
            attributes.update(self._received_attributes(self._items))
        self._span, self._token = start_current_span(RETRIEVAL_SELECT_SPAN, attributes)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Write what was kept or mark the error, end the span and restore the context."""
        span, token = self._span, self._token
        if span is None or token is None:
            raise RuntimeError("the selection span has not started")
        self._token = None
        try:
            if exc is not None:
                record_failure(span, exc)
            elif self._declared and not self._unknown:
                span.set_attributes(_kept_attributes(self._kept))
            else:
                warn_once(
                    "selection:kept",
                    f"ctxflow: selection {self._name!r} does not say what it kept: call keep() "
                    "with a list of items or ids, or return one from the decorated function",
                )
        finally:
            end_current_span(span, token)

    def _received_attributes(self, items: object) -> dict[str, AttributeValue]:
        described = _describe_all(items, lambda item: _describe(item, self._key))
        if described is None:
            warn_once(
                "selection:input",
                f"ctxflow: selection {self._name!r}: could not read its input as a list of items",
            )
            return {}
        if isinstance(items, list | tuple):
            self._remember(items, described)
        return _lists(
            described,
            SELECTION_INPUT_IDS,
            SELECTION_INPUT_HASHES,
            SELECTION_INPUT_SCORES,
            SELECTION_INPUT_METADATA,
        )

    def _remember(self, items: Sequence[object], described: list[_Item]) -> None:
        for raw, item in zip(items, described, strict=True):
            if item.id:
                self._by_id.setdefault(item.id, item)
            if _is_bare(raw):
                self._by_value.setdefault(raw, item)

    def _decorate(self, fn: Callable[_P, object]) -> Callable[_P, object]:
        """Each call runs inside its own `selection` span."""
        name = self._items
        if name is not None and not isinstance(name, str):
            raise TypeError("items must be the name of a parameter when selection() decorates")
        read = _received_reader(fn, name)

        def start(args: tuple[object, ...], kwargs: Mapping[str, object]) -> selection:
            step = selection(self._name, self._reason, source=self._source, key=self._key)
            received = read(args, kwargs)
            if isinstance(received, list | tuple):
                step._items = received
            else:
                step._received_attributes(received)  # nothing to write: it logs the warning
            return step

        return wrap_calls(fn, "selection", start, selection.keep)
