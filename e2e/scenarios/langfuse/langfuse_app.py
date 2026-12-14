"""An agent instrumented with Langfuse (`@observe` and the OpenAI drop-in), on the model stub.

Run it with `ctxflow-instrument python langfuse_app.py`. ctxflow registers the OpenTelemetry
TracerProvider first; the Langfuse client then adds its processor to that provider, so the spans
reach ctxflow and Langfuse. The Langfuse keys are dummy values and the Langfuse host is an
address nothing listens on: the app needs no Langfuse server. The runner sets the model base URL,
the exporter endpoint and headers, and the conversation and user of the run.
"""

import json
import os

import ctxflow_otel
from langfuse import get_client, observe
from langfuse.openai import OpenAI

QUESTION = "How long is the warranty on the Aurora kettle?"
POLICIES = {"warranty": "The Aurora kettle comes with a two year limited warranty."}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_policy",
            "description": "Find the policy text that answers a customer question.",
            "parameters": {
                "type": "object",
                "properties": {"topic": {"type": "string"}},
                "required": ["topic"],
            },
        },
    }
]


@observe(as_type="tool", name="lookup_policy")
def lookup_policy(topic: str) -> str:
    """Return the policy text for a topic."""
    return POLICIES.get(topic, "No policy found.")


@observe(as_type="agent", name="support-bot")
def support_bot(question: str) -> str:
    """One turn: the model calls `lookup_policy`, then answers."""
    client = OpenAI(base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"])
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "Answer from the policies."},
        {"role": "user", "content": question},
    ]
    first = client.chat.completions.create(model="gpt-4o-mini", messages=messages, tools=TOOLS)
    call = first.choices[0].message.tool_calls[0]
    result = lookup_policy(**json.loads(call.function.arguments))
    messages += [
        first.choices[0].message.model_dump(exclude_none=True),
        {"role": "tool", "tool_call_id": call.id, "content": result},
    ]
    final = client.chat.completions.create(model="gpt-4o-mini", messages=messages, tools=TOOLS)
    return final.choices[0].message.content or ""


if __name__ == "__main__":
    with ctxflow_otel.conversation(
        os.environ["CTXFLOW_E2E_CONVERSATION"], end_user_id=os.environ["CTXFLOW_E2E_USER"]
    ):
        print(support_bot(QUESTION))
    get_client().flush()
