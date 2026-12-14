"""A LlamaIndex FunctionAgent with one tool backed by a retriever, run against the model stub.

Run it with `ctxflow-instrument python llamaindex_app.py`. The runner sets the model base URL,
the exporter endpoint and headers, and the conversation and user of the run.
"""

import asyncio
import os

import ctxflow_otel
from llama_index.core import Document, VectorStoreIndex
from llama_index.core.agent.workflow import FunctionAgent
from llama_index.core.embeddings import MockEmbedding
from llama_index.llms.openai import OpenAI

QUESTION = "How long is the warranty on the Aurora kettle?"
DOCUMENTS = [
    "The Aurora kettle comes with a two year limited warranty.",
    "To descale the kettle boil water with white vinegar and rinse twice.",
    "Unused products can be returned within thirty days with the receipt.",
]


async def run() -> str:
    """One turn: the agent calls `lookup_policy`, which retrieves, then answers."""
    index = VectorStoreIndex.from_documents(
        [Document(text=t) for t in DOCUMENTS], embed_model=MockEmbedding(embed_dim=8)
    )
    retriever = index.as_retriever(similarity_top_k=2)

    async def lookup_policy(query: str) -> str:
        """Find the policy text that answers a customer question."""
        nodes = await retriever.aretrieve(query)
        return "\n".join(n.get_content() for n in nodes)

    llm = OpenAI(
        model="gpt-4o-mini",
        api_base=os.environ["OPENAI_BASE_URL"],
        api_key=os.environ["OPENAI_API_KEY"],
        # A streamed answer carries token counts only when the request asks for them.
        additional_kwargs={"stream_options": {"include_usage": True}},
    )
    agent = FunctionAgent(
        name="support-bot",
        tools=[lookup_policy],
        llm=llm,
        system_prompt="Answer from the policies.",
    )
    with ctxflow_otel.conversation(
        os.environ["CTXFLOW_E2E_CONVERSATION"],
        end_user_id=os.environ["CTXFLOW_E2E_USER"],
        turn="support-bot",
    ):
        return str(await agent.run(QUESTION))


if __name__ == "__main__":
    print(asyncio.run(run()))
