"""A Pydantic AI agent with one tool, run against the model stub.

Run it with `ctxflow-instrument python pydantic_ai_app.py`. Pydantic AI emits its own spans once
`Agent.instrument_all()` is called. The runner sets the model base URL, the exporter endpoint and
headers, and the conversation and user of the run.
"""

import asyncio
import os

import ctxflow_otel
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

QUESTION = "How long is the warranty on the Aurora kettle?"
POLICIES = {"warranty": "The Aurora kettle comes with a two year limited warranty."}


def lookup_policy(topic: str) -> str:
    """Find the policy text for a topic."""
    return POLICIES.get(topic, "No policy found.")


async def run() -> str:
    """One turn: the agent calls `lookup_policy`, then answers."""
    Agent.instrument_all()
    model = OpenAIChatModel(
        "gpt-4o-mini",
        provider=OpenAIProvider(
            base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"]
        ),
    )
    agent = Agent(
        model,
        name="support-bot",
        instructions="Answer from the policies.",
        tools=[lookup_policy],
    )
    with ctxflow_otel.conversation(
        os.environ["CTXFLOW_E2E_CONVERSATION"], end_user_id=os.environ["CTXFLOW_E2E_USER"]
    ):
        result = await agent.run(QUESTION)
    return str(result.output)


if __name__ == "__main__":
    print(asyncio.run(run()))
