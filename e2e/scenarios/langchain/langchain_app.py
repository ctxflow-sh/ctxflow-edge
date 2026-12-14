"""A LangChain agent with one tool backed by a retriever, run against the model stub.

Run it with `ctxflow-instrument python langchain_app.py`. The runner sets the model base URL,
the exporter endpoint and headers, and the conversation and user of the run.
"""

import os

import ctxflow_otel
from langchain.agents import create_agent
from langchain_core.documents import Document
from langchain_core.tools import tool
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

QUESTION = "How long is the warranty on the Aurora kettle?"
DOCUMENTS = [
    "The Aurora kettle comes with a two year limited warranty.",
    "To descale the kettle boil water with white vinegar and rinse twice.",
    "Unused products can be returned within thirty days with the receipt.",
]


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
        llm, tools=[lookup_tool], system_prompt="Answer from the policies.", name="support-bot"
    )
    # The framework spans carry no agent name, so the turn names it (`turn=` opens an agent turn).
    with ctxflow_otel.conversation(
        os.environ["CTXFLOW_E2E_CONVERSATION"],
        end_user_id=os.environ["CTXFLOW_E2E_USER"],
        turn="support-bot",
    ):
        result = agent.invoke({"messages": [{"role": "user", "content": QUESTION}]})
    return str(result["messages"][-1].content)


if __name__ == "__main__":
    print(run())
