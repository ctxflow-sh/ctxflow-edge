"""`CtxflowMiddleware` on a real `create_agent` agent, with a fake chat model.

Each case runs in a fresh interpreter (this file run as a script) and reads the spans at the
conformance harness receiver.

Contract: the README of `packages/langchain-ctxflow`.

Usage: `python test_langchain_middleware.py <case> ctxflow`.
"""

import asyncio
import json
import logging
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_ctxflow import CtxflowMiddleware
from langgraph.runtime import Runtime
from test_langchain import Exported, _execute

AGENT = "parcel-desk"
QUESTION = "Where is the parcel zebra-7?"
ANSWER = "It left the walrus depot today."
END_USER = "ctxflow.end_user.id"
RUNS = 8
WAIT_S = 30


@dataclass
class Context:
    """The runtime context of a run: who asks."""

    user_id: str


class WaitingModel(BaseChatModel):
    """A model that answers only when `RUNS` calls wait in it together."""

    threads: threading.Barrier | None = None
    tasks: asyncio.Barrier | None = None

    @property
    def _llm_type(self) -> str:
        return "waiting-model"

    def _answer(self) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(ANSWER))])

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if self.threads is not None:
            self.threads.wait()
        return self._answer()

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        if self.tasks is not None:
            async with asyncio.timeout(WAIT_S):
                await self.tasks.wait()
        return self._answer()


def _state(question: str) -> Any:
    return {"messages": [HumanMessage(question)]}


def _raises(runtime: Runtime[None]) -> str:
    raise LookupError("no session")


INVALID: dict[str, Callable[[Runtime[None]], Any]] = {
    "raises": _raises,
    "number": lambda runtime: 42,
    "empty": lambda runtime: "",
    "spaces": lambda runtime: " user-7 ",
    "too_long": lambda runtime: "u" * 257,
}


class Warnings(logging.Handler):
    """Every warning or error that the run logs."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _invalid_end_user(kind: str) -> None:
    warnings = Warnings()
    logging.getLogger().addHandler(warnings)
    agent = create_agent(
        WaitingModel(), name=AGENT, middleware=[CtxflowMiddleware(end_user_id=INVALID[kind])]
    )
    result = agent.invoke(_state(QUESTION))
    print(json.dumps({"answer": result["messages"][-1].content, "warnings": warnings.messages}))


def _every_way() -> None:
    """One run with each of invoke, ainvoke, stream and astream."""
    agent = create_agent(
        WaitingModel(), name=AGENT, middleware=[CtxflowMiddleware(end_user_id="user-7")]
    )

    async def run_async() -> list[str]:
        result = await agent.ainvoke(_state(QUESTION))
        chunks = [c async for c in agent.astream(_state(QUESTION), stream_mode="values")]
        return [result["messages"][-1].content, chunks[-1]["messages"][-1].content]

    answers = [
        agent.invoke(_state(QUESTION))["messages"][-1].content,
        list(agent.stream(_state(QUESTION), stream_mode="values"))[-1]["messages"][-1].content,
        *asyncio.run(run_async()),
    ]
    print(json.dumps(answers))


def _concurrent() -> None:
    """`RUNS` runs in threads, then `RUNS` in asyncio, all inside the model at the same time."""
    model = WaitingModel(
        threads=threading.Barrier(RUNS, timeout=WAIT_S), tasks=asyncio.Barrier(RUNS)
    )

    def end_user(runtime: Runtime[Context]) -> str:
        return runtime.context.user_id

    agent = create_agent(
        model,
        name=AGENT,
        context_schema=Context,
        middleware=[CtxflowMiddleware(end_user_id=end_user)],
    )

    def run(user: str) -> None:
        agent.invoke(_state(f"Question of {user}"), context=Context(user))

    async def run_all() -> None:
        await asyncio.gather(
            *(
                agent.ainvoke(_state(f"Question of {user}"), context=Context(user))
                for user in (f"task-{i}" for i in range(RUNS))
            )
        )

    with ThreadPoolExecutor(RUNS) as pool:
        list(pool.map(run, (f"thread-{i}" for i in range(RUNS))))
    asyncio.run(run_all())


CASES: dict[str, Callable[[], None]] = {
    **{kind: partial(_invalid_end_user, kind) for kind in INVALID},
    "every_way": _every_way,
    "concurrent": _concurrent,
}


def _run(case: str, extra: dict[str, str] | None = None) -> tuple[list[Exported], Any]:
    """The spans of a case and what it printed, if it printed."""
    spans, stdout = _execute(__file__, case, extra=extra)
    return spans, json.loads(stdout) if stdout else None


def _end_users(spans: list[Exported]) -> set[str]:
    return {span.attributes[END_USER] for span in spans if END_USER in span.attributes}


@pytest.mark.parametrize("kind", list(INVALID))
def test_end_user_function_that_fails_writes_no_end_user(kind: str) -> None:
    """A function that raises or returns an invalid id: an answer, no end user, one warning."""
    spans, printed = _run(kind)
    assert printed["answer"] == ANSWER
    assert spans, "nothing was exported"
    assert _end_users(spans) == set()
    assert len(printed["warnings"]) == 1, printed["warnings"]


def test_disabled_sdk_answers_and_exports_nothing() -> None:
    """`OTEL_SDK_DISABLED=true`: the agent answers in every way and no span leaves."""
    spans, answers = _run("every_way", extra={"OTEL_SDK_DISABLED": "true"})
    assert answers == [ANSWER] * 4
    assert spans == []
    # The same app exports when the SDK is on, so the silence above is the variable's.
    assert _end_users(_run("every_way")[0]) == {"user-7"}


def test_concurrent_runs_each_have_their_own_end_user() -> None:
    """Threads and asyncio: each trace has the end user of its own run and no other."""
    spans, _ = _run("concurrent")
    traces: dict[str, list[Exported]] = {}
    for span in spans:
        traces.setdefault(span.trace, []).append(span)
    found = {}
    for trace in traces.values():
        (root,) = [span for span in trace if span.root]
        found[root.attributes["input.value"]] = _end_users(trace)
    users = [f"{way}-{i}" for way in ("thread", "task") for i in range(RUNS)]
    assert len(traces) == len(users)
    assert found == {f"Question of {user}": {user} for user in users}


if __name__ == "__main__":
    CASES[sys.argv[1]]()
