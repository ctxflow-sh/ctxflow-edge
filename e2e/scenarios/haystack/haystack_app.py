"""A Haystack Agent with one tool backed by a retriever, run against the model stub.

Run it with `python haystack_app.py`. The runner sets the model base URL, the exporter endpoint
and headers, and the conversation and user of the run.
"""

import os

import ctxflow_otel
from haystack import Document
from haystack.components.agents import Agent
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.components.retrievers.in_memory import InMemoryBM25Retriever
from haystack.dataclasses import ChatMessage
from haystack.document_stores.in_memory import InMemoryDocumentStore
from haystack.tools import create_tool_from_function
from haystack.utils import Secret
from openinference.instrumentation import OITracer, TraceConfig
from openinference.instrumentation.haystack import HaystackInstrumentor
from opentelemetry import trace

QUESTION = "How long is the warranty on the Aurora kettle?"
DOCUMENTS = [
    "The Aurora kettle comes with a two year limited warranty.",
    "To descale the kettle boil water with white vinegar and rinse twice.",
    "Unused products can be returned within thirty days with the receipt.",
]


# Instrument after the imports above: the instrumentor wraps only the components already imported.
ctxflow_otel.init()
HaystackInstrumentor().instrument()
# The instrumentor makes no span for a tool call of an Agent: this tracer makes the TOOL span.
tracer = OITracer(trace.get_tracer("haystack-app"), TraceConfig())


def run() -> str:
    """One turn: the agent calls `lookup_policy`, which retrieves, then answers."""
    store = InMemoryDocumentStore()
    store.write_documents([Document(content=t) for t in DOCUMENTS])
    retriever = InMemoryBM25Retriever(document_store=store, top_k=2)

    @tracer.tool(name="lookup_policy")
    def lookup_policy(query: str) -> str:
        """Find the policy text that answers a customer question.

        :param query: the customer question.
        """
        found = retriever.run(query=query)["documents"]
        return "\n".join(d.content or "" for d in found)

    agent = Agent(
        chat_generator=OpenAIChatGenerator(
            model="gpt-4o-mini",
            api_base_url=os.environ["OPENAI_BASE_URL"],
            api_key=Secret.from_token(os.environ["OPENAI_API_KEY"]),
            generation_kwargs={"stream_options": {"include_usage": True}},
        ),
        tools=[create_tool_from_function(lookup_policy)],
        system_prompt="Answer from the policies.",
    )
    with ctxflow_otel.conversation(
        os.environ["CTXFLOW_E2E_CONVERSATION"],
        end_user_id=os.environ["CTXFLOW_E2E_USER"],
        turn="support-bot",
    ):
        result = agent.run(messages=[ChatMessage.from_user(QUESTION)])
    return str(result["last_message"].text)


if __name__ == "__main__":
    print(run())
