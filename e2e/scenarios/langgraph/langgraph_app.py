"""A LangGraph ReAct graph with one tool backed by a retriever, run against the model stub.

Run it with `ctxflow-instrument python langgraph_app.py`. The runner sets the model base URL,
the exporter endpoint and headers, and the conversation and user of the run.
"""

import os

import ctxflow_otel
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

QUESTION = "How long is the warranty on the Aurora kettle?"
# The input carries the whole chat, as a stateless chat app sends it: the turn is the last question.
HISTORY: list[AnyMessage] = [
    SystemMessage("Answer from the policies."),
    HumanMessage("Can I return an unused kettle?"),
    AIMessage("Yes, within thirty days with the receipt."),
]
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
    model = llm.bind_tools([lookup_tool])

    def call_model(state: MessagesState) -> MessagesState:
        """The model node: answer or ask for the tool."""
        return {"messages": [model.invoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", ToolNode([lookup_tool]))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    agent = graph.compile(name="support-bot")
    # The run of the graph is the turn: its name is the agent, its messages the question and answer.
    with ctxflow_otel.conversation(
        os.environ["CTXFLOW_E2E_CONVERSATION"],
        end_user_id=os.environ["CTXFLOW_E2E_USER"],
    ):
        result = agent.invoke({"messages": [*HISTORY, HumanMessage(QUESTION)]})
    return str(result["messages"][-1].content)


if __name__ == "__main__":
    print(run())
