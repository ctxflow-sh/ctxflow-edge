"""`prompt()`: a prompt managed in ctxflow for a block, with its spans marked."""

import asyncio
import contextlib
import hashlib
import itertools
import re
import sys
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass
from types import TracebackType
from typing import Final
from weakref import WeakValueDictionary, ref

from opentelemetry import context
from opentelemetry.context import Context

from ctxflow_otel._prompt_cache import State, Variant, cache
from ctxflow_otel._scope import check_text
from ctxflow_otel.conversation import current_conversation_id
from ctxflow_otel.identity import (
    _PROMPT_CONTEXT_KEY,
    PromptMark,
    ended_marks,
    open_prompt_marks,
    prompt_marks,
)

__all__ = ["Prompt", "prompt"]

_NAME: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_VARIABLE: Final = re.compile(r"\{\{[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*\}\}")
_BUCKETS: Final = 100

# Its tokens only reset in the context that made them: how a block knows where it started.
_here: ContextVar[None] = ContextVar("ctxflow_prompt_here")
_order = itertools.count()


@dataclass(frozen=True, slots=True)
class Prompt:
    """The prompt of a block: `version` is None when `text` is the fallback of the app."""

    name: str
    version: int | None
    text: str

    def render(self, /, **variables: str) -> str:
        """`text` with each `{{variable}}` replaced by its argument, in one pass (a value is never
        expanded). A missing variable is a `ValueError` and a value that is not text a `TypeError`,
        both naming it; an extra argument is ignored."""

        def value(match: re.Match[str]) -> str:
            name = match[1]
            if name not in variables:
                raise ValueError(f"prompt {self.name!r} needs the variable {name!r}")
            found = variables[name]
            if not isinstance(found, str):
                raise TypeError(f"{name} must be text")
            return found

        return _VARIABLE.sub(value, self.text)


@dataclass(eq=False)
class _Block:
    """An open block: its mark and what its end needs. The context that it started in owns it
    (and the copies of that context), so it does not outlive them."""

    owner: "prompt"
    order: int
    frame: int  # `id` of the frame of the `with`: the same at its start and at its end
    mark: PromptMark
    here: Token[None]
    carried: Context  # the OpenTelemetry context that the block attached
    token: Token[Context]

    def started_here(self) -> bool:
        """Whether this is the execution context that the block started in (true only once)."""
        try:
            _here.reset(self.here)
        except ValueError:
            return False
        return True


# The blocks that the execution context started, or inherited from the one that did.
_blocks: ContextVar[tuple[_Block, ...]] = ContextVar("ctxflow_prompt_blocks")


def _forget(mark: PromptMark) -> None:
    """Take `mark` out of the open blocks of this execution context."""
    prompt_marks.set(tuple(other for other in prompt_marks.get(()) if other is not mark))


def _assign(seed: str, key: str, variants: tuple[Variant, ...]) -> Variant:
    """The variant of `key`: the same in every ctxflow SDK, to the bit. `variants` are in
    ascending version and their weights sum 100."""
    # A lone surrogate is U+FFFD in UTF-8, as in other languages.
    text = f"{seed}:{key}".encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    bucket = int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big") % _BUCKETS
    total = 0
    for variant in variants:
        total += variant.weight
        if total > bucket:
            break
    return variant


class prompt:
    """Context manager: the live version of the prompt `name`, marked on the block's spans.

    `with prompt("support-answer", fallback=TEXT) as p` gives a `Prompt`. The version is chosen when
    the block starts, from `key`, else the id of the enclosing conversation, else a random value,
    so one conversation keeps its version. The download is kept for 60 seconds and then refreshed in
    the background; only the first use waits for it (2 seconds at most; with `async with` the event
    loop is not blocked). Without a copy the block takes `fallback`, or raises `RuntimeError`.

    Every span that starts inside has `ctxflow.prompt.name` and `ctxflow.prompt.version` (only the
    name with the fallback). The marks are process-local, never in the baggage, and the inner block
    wins. No span is opened and the span around the block is not marked.
    """

    def __init__(self, name: str, key: str | None = None, fallback: str | None = None) -> None:
        """Check the arguments; a bad one is an error that names it, also with a `fallback`."""
        if not isinstance(name, str):
            raise TypeError("name must be text")
        if not _NAME.fullmatch(name):
            raise ValueError("name must match [a-z0-9][a-z0-9._-]{0,127}")
        if fallback is not None and not isinstance(fallback, str):
            raise TypeError("fallback must be text")
        self._name = name
        self._key = check_text("key", key) if key is not None else None
        self._fallback = fallback
        # The open ones of every context, for an end in another context than the start.
        self._open_blocks: WeakValueDictionary[int, _Block] = WeakValueDictionary()

    def __enter__(self) -> Prompt:
        """Choose the version and make its marks current; waits for a first download."""
        frame = id(sys._getframe(1))
        state, wait = cache.prepare(self._name)
        if wait is not None:
            with contextlib.suppress(TimeoutError):  # `peek` says that there is no copy
                wait.done.result(wait.timeout)
        return self._open(state, frame)

    async def __aenter__(self) -> Prompt:
        """As `__enter__`, without blocking the event loop."""
        frame = id(sys._getframe(1))
        state, wait = cache.prepare(self._name)
        if wait is not None:
            # `wait` never cancels: other blocks wait for the same download.
            await asyncio.wait([asyncio.wrap_future(wait.done)], timeout=wait.timeout)
        return self._open(state, frame)

    def _open(self, state: State, frame: int) -> Prompt:
        answer, cause = cache.peek(state)
        if answer is not None:
            key = self._key or current_conversation_id() or uuid.uuid4().hex
            variant = _assign(answer.seed, key, answer.variants)
            chosen = Prompt(self._name, variant.version, variant.text)
        elif self._fallback is not None:
            chosen = Prompt(self._name, None, self._fallback)
        else:
            raise RuntimeError(
                f"prompt {self._name!r} is not available and has no fallback: {cause}"
            )
        self._attach(chosen, frame)
        return chosen

    def _attach(self, chosen: Prompt, frame: int) -> None:
        """Make the marks of a new block current."""
        mark = PromptMark(chosen.name, chosen.version)
        marks = (*open_prompt_marks(), mark)
        mark.knows = tuple(ref(other) for other in marks)
        carried = context.set_value(_PROMPT_CONTEXT_KEY, marks)
        # What ended in another context goes now, so that a long-lived one does not grow.
        prompt_marks.set((*(other for other in prompt_marks.get(()) if not other.ended), mark))
        token = context.attach(carried)
        block = _Block(self, next(_order), frame, mark, _here.set(None), carried, token)
        _blocks.set((*(other for other in _blocks.get(()) if not other.mark.ended), block))
        self._open_blocks[block.order] = block

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """End the mark of the block, in any order; it never raises."""
        self._exit(id(sys._getframe(1)))

    def _exit(self, frame: int) -> None:
        """End the block of the `with` of `frame`; else (entered and left by hand) the innermost."""
        # Work that started inside the block keeps the mark: the end counts in this context only.
        mine = [b for b in _blocks.get(()) if b.owner is self and not b.mark.ended]
        opened = [b for r in self._open_blocks.valuerefs() if (b := r()) and not b.mark.ended]
        framed = [b for b in opened if b.frame == frame]
        for block in reversed([b for b in mine if b.frame == frame] or ([] if framed else mine)):
            if block.started_here():
                self._end_here(block)
                return
        # Another context than the start: end the block for all, if there is no doubt which one.
        # Two threads that do it for the same block do no harm.
        if framed or len(opened) == 1:
            block = (framed or opened)[-1]
            block.mark.ended = True
            self._open_blocks.pop(block.order, None)
            _forget(block.mark)

    def _end_here(self, block: _Block) -> None:
        self._open_blocks.pop(block.order, None)
        _blocks.set(tuple(other for other in _blocks.get(()) if other is not block))
        _forget(block.mark)
        alive = tuple(reference for reference in ended_marks.get(()) if reference() is not None)
        ended_marks.set((*alive, ref(block.mark)))
        # Only when nothing was attached over it: putting the context back undoes no other block.
        if context.get_current() is block.carried:
            context.detach(block.token)

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Put the outer marks back."""
        self._exit(id(sys._getframe(1)))
