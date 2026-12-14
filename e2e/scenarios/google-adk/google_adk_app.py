"""A Google ADK agent with one tool, run against the model stub through ADK's LiteLLM model.

Run it with `ctxflow-instrument python google_adk_app.py`. ADK emits its own spans. The runner sets
the model base URL, the exporter endpoint and headers, and the conversation and user of the run.
"""

import asyncio
import os

import ctxflow_otel
from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import InMemoryRunner
from google.genai import types

QUESTION = "How long is the warranty on the Aurora kettle?"
APP_NAME = "support"
POLICIES = {"warranty": "The Aurora kettle comes with a two year limited warranty."}


def lookup_policy(topic: str) -> str:
    """Find the policy text for a topic."""
    return POLICIES.get(topic, "No policy found.")


async def run() -> str:
    """One turn: the agent calls `lookup_policy`, then answers."""
    agent = LlmAgent(
        name="support_bot",
        model=LiteLlm(
            model="openai/gpt-4o-mini",
            api_base=os.environ["OPENAI_BASE_URL"],
            api_key=os.environ["OPENAI_API_KEY"],
        ),
        instruction="Answer from the policies.",
        tools=[lookup_policy],
    )
    runner = InMemoryRunner(agent=agent, app_name=APP_NAME)
    user = os.environ["CTXFLOW_E2E_USER"]
    session = await runner.session_service.create_session(app_name=APP_NAME, user_id=user)
    answer = ""
    with ctxflow_otel.conversation(os.environ["CTXFLOW_E2E_CONVERSATION"], end_user_id=user):
        async for event in runner.run_async(
            user_id=user,
            session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=QUESTION)]),
        ):
            if event.is_final_response() and event.content and event.content.parts:
                answer = event.content.parts[0].text or ""
    return answer


if __name__ == "__main__":
    print(asyncio.run(run()))
