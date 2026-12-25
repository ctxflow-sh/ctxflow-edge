"""`prompt()`: a prompt managed in ctxflow for a block, with its spans marked."""

import asyncio
import contextlib
import hashlib
import re
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass
from types import TracebackType
from typing import Final

from opentelemetry import context
from opentelemetry.context import Context

from ctxflow_otel._prompt_cache import State, Variant, cache
from ctxflow_otel._scope import check_text
from ctxflow_otel.conversation import current_conversation_id
from ctxflow_otel.identity import (
    _PROMPT_CONTEXT_KEY,
    PromptMark,
    open_prompt_marks,
    prompt_marks,
)

__all__ = ["Prompt", "prompt"]

_NAME: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_VARIABLE: Final = re.compile(r"\{\{[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*\}\}")
_BUCKETS: Final = 100

# Its tokens only reset in the context that made them: how a block knows where it started.
_here: ContextVar[None] = ContextVar("ctxflow_prompt_here")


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
class _Block(PromptMark):
    """An open block: its mark and what its end needs."""

    owner: object = None
    here: Token[None] | None = None
    carried: Context | None = None  # the OpenTelemetry context that the block attached
    token: Token[Context] | None = None

    def started_here(self) -> bool:
        """Whether this is the execution context that the block started in."""
        if self.here is None:
            return False
        try:
            _here.reset(self.here)
        except ValueError:
            return False
        return True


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
        self._blocks: list[_Block] = []  # open ones, from every context

    def __enter__(self) -> Prompt:
        """Choose the version and make its marks current; waits for a first download."""
        state, wait = cache.prepare(self._name)
        if wait is not None:
            with contextlib.suppress(TimeoutError):  # `peek` says that there is no copy
                wait.done.result(wait.timeout)
        return self._open(state)

    async def __aenter__(self) -> Prompt:
        """As `__enter__`, without blocking the event loop."""
        state, wait = cache.prepare(self._name)
        if wait is not None:
            # `wait` never cancels: other blocks wait for the same download.
            await asyncio.wait([asyncio.wrap_future(wait.done)], timeout=wait.timeout)
        return self._open(state)

    def _open(self, state: State) -> Prompt:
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
        block = _Block(chosen.name, chosen.version, owner=self, here=_here.set(None))
        marks = (*open_prompt_marks(), block)
        prompt_marks.set(marks)
        block.carried = context.set_value(_PROMPT_CONTEXT_KEY, marks)
        block.token = context.attach(block.carried)
        self._blocks.append(block)
        return chosen

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """End the mark of the block, in any order; it never raises. The OpenTelemetry context is
        put back only when nothing was attached over it, so no other block is undone."""
        for block in reversed(prompt_marks.get(())):
            if (
                isinstance(block, _Block)
                and block.owner is self
                and not block.ended
                and block.started_here()
            ):
                self._end(block)
                if block.token is not None and context.get_current() is block.carried:
                    context.detach(block.token)
                return
        # Another context than the start: end the block only if there is no doubt which one it is.
        if len(self._blocks) == 1:
            self._end(self._blocks[0])

    def _end(self, block: _Block) -> None:
        block.ended = True
        self._blocks.remove(block)
        prompt_marks.set(tuple(mark for mark in prompt_marks.get(()) if not mark.ended))

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace_back: TracebackType | None,
    ) -> None:
        """Put the outer marks back."""
        self.__exit__(kind, error, trace_back)
