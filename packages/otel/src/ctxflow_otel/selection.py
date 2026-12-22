"""`selection()`: mark a step that receives items and passes on only some of them.

A reranker, a decision model, a filter or a cut to a token budget: any step of the application.
It works as a context manager (`with` or `async with`) and as a decorator of a sync or async
function. The span is `retrieval.select`: what the step received and what it kept, as ids, text
hashes, scores and source keys. The text of an item is read to hash it and is never written.
"""

import contextlib
import inspect
import json
import math
from collections.abc import Callable, Mapping, Sequence
from contextvars import Token
from dataclasses import dataclass, replace
from numbers import Integral, Real
from types import TracebackType
from typing import Final, ParamSpec, Self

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
from opentelemetry.trace import Span, Status, StatusCode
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
from ctxflow_otel.text import normalize_text, text_hash

__all__ = ["selection"]

_P = ParamSpec("_P")

_ID_NAMES: Final = ("node_id", "id_", "id")
_TEXT_NAMES: Final = ("text", "content", "page_content")
_SOURCE_KEYS: Final = (SOURCE_ID, SOURCE_VERSION, SOURCE_HASH, CHUNKER_VERSION, EMBED_MODEL)
_METHOD_OWNERS: Final = ("self", "cls")
_MAX_FLOAT_ID: Final = 2**53 - 1  # above it a float no longer holds every whole number

_Key = Callable[[object], object]

# Told of every selection step that starts, with its span and the attributes it starts with.
start_listeners: list[Callable[[Span, Mapping[str, AttributeValue]], None]] = []


@dataclass(frozen=True, slots=True)
class _Item:
    """What leaves of one item: no text."""

    id: str
    hash: str
    score: float | None
    metadata: dict[str, str]


# An entry that cannot be read keeps its place in the lists.
_UNREADABLE: Final = _Item("", "", None, {})


def _field(item: object, name: str) -> object:
    """The key `name` of a mapping or the attribute `name` of an object; None if it cannot be
    read (some libraries raise from a property, for example the text of an image node)."""
    try:
        if isinstance(item, Mapping):
            return item.get(name)
        return getattr(item, name, None)
    except Exception:
        return None


def _bare_value(value: object) -> str | int | float | None:
    """A string or a number on its own (not a boolean) as a plain `str`, `int` or `float`, so
    that a subclass of the application cannot change how it compares or hashes; else None."""
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        return int(value) if isinstance(value, Integral) else float(value)
    except Exception:
        return None


def _is_whole(value: float) -> bool:
    """A float that is a whole number and still exact."""
    return value.is_integer() and abs(value) <= _MAX_FLOAT_ID


def _as_id(value: object) -> str:
    """A string as it is, an integer or a whole float (`2.0`) as its digits; else no id."""
    bare = _bare_value(value)
    if bare is None or (isinstance(bare, float) and not _is_whole(bare)):
        return ""
    return bare if isinstance(bare, str) else str(int(bare))


def _node(item: object) -> object:
    """The node of a wrapper (`{node, score}`, a LlamaIndex `NodeWithScore`), else `item`."""
    node = _field(item, "node")
    if (
        node is None
        or isinstance(node, bool)
        or _storage(node) is not None
        or inspect.isroutine(node)
    ):
        return item
    return item if _bare_value(node) is not None else node


def _is_text(value: str) -> bool:
    """A string that cannot be an id: it has a line break or is longer than an id can be."""
    return bool(value) and (len(value) > MAX_VALUE_LENGTH or value.splitlines() != [value])


def _score(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        number = float(value)
    except Exception:  # for example an integer too large for a float
        return None
    return number if math.isfinite(number) else None


def _metadata_value(value: object) -> str:
    """The value of a source key as text (a number is sent as a string); `""` for none."""
    bare = _bare_value(value)
    if isinstance(bare, float) and math.isfinite(bare) and not _is_whole(bare):
        return repr(bare)
    return _as_id(bare)


def _source_keys(metadata: object) -> dict[str, str]:
    if not isinstance(metadata, Mapping):
        return {}
    values = ((key, _metadata_value(_field(metadata, key))) for key in _SOURCE_KEYS)
    return {key: value for key, value in values if value}


def _describe_bare(value: str | int | float, item: object, key: _Key | None) -> _Item:
    """A string or a number on its own. With `key` a string is the text of the item; without it,
    an id, unless it can only be a text."""
    text = value if isinstance(value, str) and (key is not None or _is_text(value)) else ""
    if key is not None:
        item_id = _as_id(key(item))
    elif text:
        warn_once(
            "selection:text",
            "ctxflow: selection got a text where an id goes: only its hash is sent. Pass key= to "
            "give each text its id.",
        )
        item_id = ""
    else:
        item_id = _as_id(value)
    return _Item(item_id, text_hash(text) or "", None, {})


def _describe(item: object, key: _Key | None) -> _Item:
    """The `_Item` of one entry. It never fails: an entry it cannot read, also one `key` raises
    on, is empty and keeps its place."""
    try:
        return _read_item(item, key)
    except Exception:  # also the `key` of the application: it must not break its code
        warn_once(
            "selection:entry",
            "ctxflow: selection could not read an item (did key raise?): it is sent empty",
        )
        return _UNREADABLE


def _member(entry: object) -> object:
    """The item of an entry: the first member of a pair, else the entry."""
    pair = _pair(entry)
    return entry if pair is None else pair[0]


def _with_pair_score(described: _Item, entry: object) -> _Item:
    pair = _pair(entry)
    return described if pair is None else replace(described, score=_score(pair[1]))


def _read_item(entry: object, key: _Key | None) -> _Item:
    """`key` gets the entry as the application gave it, also a pair."""
    item = _member(entry)
    if item is None or isinstance(item, bool):
        return _with_pair_score(_UNREADABLE, entry)
    value = _bare_value(item)
    if value is not None:
        return _with_pair_score(_describe_bare(value, entry, key), entry)
    node = _node(item)
    if key is None:
        item_id = next(filter(None, (_as_id(_field(node, n)) for n in _ID_NAMES)), "")
    else:
        item_id = _as_id(key(entry))
    texts = (_bare_value(_field(node, n)) for n in _TEXT_NAMES)
    text = next((t for t in texts if isinstance(t, str) and normalize_text(t)), "")
    described = _Item(
        item_id,
        text_hash(text) or "",
        _score(_field(item, "score")),
        _source_keys(_field(node, "metadata")),
    )
    return _with_pair_score(described, entry)


def _is_row(value: object) -> bool:
    """A named tuple, such as a database row: an object with fields, not a list."""
    return isinstance(value, tuple) and isinstance(getattr(type(value), "_fields", None), tuple)


def _storage(value: object) -> list[object] | None:
    """A copy of a list or a plain tuple, else None. It reads the storage itself: it runs no code
    of a subclass, so it cannot use up what the application is going to read."""
    if isinstance(value, list):
        return list.__getitem__(value, slice(None))
    if isinstance(value, tuple) and not _is_row(value):
        return list(tuple.__getitem__(value, slice(None)))
    return None


def _pair(value: object) -> tuple[object, object] | None:
    """`value` as `(item, score)`: a list or a plain tuple of two whose second member is a number
    and whose first is not a list or a plain tuple; else None."""
    members = _storage(value)
    if members is None or len(members) != 2:  # noqa: PLR2004 - a pair
        return None
    item, score = members
    if isinstance(score, bool) or not isinstance(score, Real) or _storage(item) is not None:
        return None
    return item, score


def _is_object(value: object) -> bool:
    """Not a string, a number, a boolean or None."""
    return not (value is None or isinstance(value, bool) or _bare_value(value) is not None)


def _snapshot(items: object) -> list[object] | None:
    """A copy of a list or a tuple of items, else None. Not one: a named tuple, a value with a list
    or a tuple inside that is not a pair, such as `(items, reason)`, and an object with its score
    on its own."""
    entries = _storage(items)
    if entries is None:
        return None
    # `(chunk, 0.5)` as the whole value is one scored item. With a string, a number or None first
    # it is a list of two entries, such as `[7, 9]` or `("a", 2.5)`.
    pair = _pair(entries)
    if pair is not None and _is_object(pair[0]):
        return None
    nested = any(_storage(e) is not None and _pair(e) is None for e in entries)
    return None if nested else entries


def read_items(value: object) -> list[_Item] | None:
    """The items of `value` by the rules of `selection()`, without a key; None if it is not a list
    of items. For the steps this package marks by itself."""
    snapshot = _snapshot(value)
    return None if snapshot is None else [_describe(item, None) for item in snapshot]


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


def input_attributes(items: list[_Item]) -> dict[str, AttributeValue]:
    """The `ctxflow.selection.input_*` attributes of what a step received."""
    return _lists(
        items,
        SELECTION_INPUT_IDS,
        SELECTION_INPUT_HASHES,
        SELECTION_INPUT_SCORES,
        SELECTION_INPUT_METADATA,
    )


def kept_attributes(items: list[_Item]) -> dict[str, AttributeValue]:
    """The `ctxflow.retrieval.item_*` attributes of what a step kept."""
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
        self._by_value: dict[str | int | float, _Item] = {}
        self._by_hash: dict[str, _Item] = {}  # to find an object that comes back as its text
        self._objects_only = False  # received something, and no bare string or number
        self._input_unreadable = False  # received a value that is not a list of items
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
        try:
            snapshot = _snapshot(items)
            if snapshot is not None:
                described = [self._describe_kept(item) for item in snapshot]
                self._declared = True
                self._kept += described
                return
        except Exception:  # our failure must not break the code of the application
            pass
        self._unknown = True

    def _describe_kept(self, entry: object) -> _Item:
        value = _bare_value(_member(entry))
        if value is None:
            return _describe(entry, self._key)
        found = self._by_value.get(value) or self._by_id.get(_as_id(value))
        if found is None:
            # After receiving objects, or something that could not be read (then without `key`),
            # a string that is not an id of theirs may be a text: it never leaves as an id.
            unread = self._input_unreadable and self._key is None
            if not (isinstance(value, str) and (self._objects_only or unread)):
                return _describe(entry, None if self._objects_only else self._key)
            digest = text_hash(value) or ""
            found = self._by_hash.get(digest) or _Item("", digest, None, {})
        return _with_pair_score(found, entry)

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
        for listener in start_listeners:
            with contextlib.suppress(Exception):  # it must not break the step
                listener(self._span, attributes)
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
                span.set_attributes(kept_attributes(self._kept))
            else:
                warn_once(
                    "selection:kept",
                    f"ctxflow: selection {self._name!r} does not say what it kept: call keep() "
                    "with a list of items or ids, or return one from the decorated function (one "
                    "that returns more than the items needs the `with` form and keep())",
                )
        except Exception:  # for example an exception of the user whose text cannot be read
            if exc is not None:
                span.set_status(Status(StatusCode.ERROR))
        finally:
            end_current_span(span, token)

    def _received_attributes(self, items: object) -> dict[str, AttributeValue]:
        """The `input_*` attributes, and what `keep()` needs to know about them."""
        try:
            snapshot = _snapshot(items)
            if snapshot is not None:
                self._objects_only = bool(snapshot) and all(
                    _bare_value(_member(entry)) is None for entry in snapshot
                )
                described = [_describe(item, self._key) for item in snapshot]
                self._remember(snapshot, described)
                return input_attributes(described)
        except Exception:  # our failure must not break the code of the application
            pass
        self._input_unreadable = True
        warn_once(
            "selection:input",
            f"ctxflow: selection {self._name!r}: could not read its input as a list of items",
        )
        return {}

    def _remember(self, items: list[object], described: list[_Item]) -> None:
        for raw, item in zip(items, described, strict=True):
            if item.id:
                self._by_id[item.id] = item  # the same id twice: the last one
            if item.hash:
                self._by_hash[item.hash] = item
            value = _bare_value(_member(raw))
            if value is not None:
                self._by_value[value] = item

    def _decorate(self, fn: Callable[_P, object]) -> Callable[_P, object]:
        """Each call runs inside its own `selection` span."""
        name = self._items
        if name is not None and not isinstance(name, str):
            raise TypeError("items must be the name of a parameter when selection() decorates")
        read = _received_reader(fn, name)

        def start(args: tuple[object, ...], kwargs: Mapping[str, object]) -> selection:
            step = selection(self._name, self._reason, source=self._source, key=self._key)
            try:
                received = read(args, kwargs)
            except Exception:  # reading the arguments must not break the call
                received = object()  # not a list of items: it is reported as unreadable
            if isinstance(received, list | tuple):
                step._items = received
            elif received is not None:  # None: no items were given
                step._received_attributes(received)  # nothing to write: it logs the warning
            return step

        return wrap_calls(fn, "selection", start, selection.keep)
