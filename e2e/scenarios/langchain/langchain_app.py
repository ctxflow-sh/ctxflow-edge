"""A LangChain agent with one tool backed by a retriever, run against the model stub.

Run it with `python langchain_app.py`: `CtxflowMiddleware` is the only ctxflow code. The runner
sets the model base URL, the exporter endpoint and headers, and the conversation and user of
the run.
"""

import os
from dataclasses import dataclass

from langchain.agents import create_agent
from langchain_core.documents import Document
from langchain_core.tools import tool
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_ctxflow import CtxflowMiddleware
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langgraph.runtime import Runtime

QUESTION = "How long is the warranty on the Aurora kettle?"
DOCUMENTS = [
    "The Aurora kettle comes with a two year limited warranty.",
    "To descale the kettle boil water with white vinegar and rinse twice.",
    "Unused products can be returned within thirty days with the receipt.",
]


@dataclass
class Context:
    """The runtime context of a run: who asks."""

    user_id: str


def end_user(runtime: Runtime[Context]) -> str | None:
    """The end user of the run, from its context."""
    return runtime.context.user_id


def run() -> str:
    """One turn: the agent calls `lookup_policy`, which retrieves, then answers."""
    embeddings = OpenAIEmbeddings(
        model="text-embedding-3-small",
        base_url=os.environ["OPENAI_BASE_URL"],
        api_key=os.environ["OPENAI_API_KEY"],
        check_embedding_ctx_length=False,
    )
    store = InMemoryVectorStore.from_documents(
        [Document(page_content=t) for t in DOCUMENTS], embeddings
    )
    retriever = store.as_retriever(search_kwargs={"k": 2})

    def lookup_policy(query: str) -> str:
        """Find the policy text that answers a customer question."""
        return "\n".join(d.page_content for d in retriever.invoke(query))

    lookup_tool = tool(lookup_policy)

    llm = ChatOpenAI(
        model="gpt-4o-mini",
        base_url=os.environ["OPENAI_BASE_URL"],
        api_key=os.environ["OPENAI_API_KEY"],
    )
    agent = create_agent(
        llm,
        tools=[lookup_tool],
        system_prompt="Answer from the policies.",
        name="support-bot",
        context_schema=Context,
        middleware=[CtxflowMiddleware(end_user_id=end_user)],
    )
    # The thread is the conversation; the context carries the end user.
    result = agent.invoke(
        {"messages": [{"role": "user", "content": QUESTION}]},
        {"configurable": {"thread_id": os.environ["CTXFLOW_E2E_CONVERSATION"]}},
        context=Context(user_id=os.environ["CTXFLOW_E2E_USER"]),
    )
    return str(result["messages"][-1].content)


if __name__ == "__main__":
    print(run())
