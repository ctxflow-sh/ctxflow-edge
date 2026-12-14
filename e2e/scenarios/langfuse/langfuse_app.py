"""An agent instrumented with Langfuse (`@observe` and the OpenAI drop-in), on the model stub.

Run it with `ctxflow-instrument python langfuse_app.py`. ctxflow registers the OpenTelemetry
TracerProvider first; the Langfuse client then adds its processor to that provider. Its exporter
discards the spans, because ctxflow is the only destination, so the app needs no Langfuse server
and no real keys. The runner sets the model base URL, the exporter endpoint and headers, and the
conversation and user of the run.
"""

import json
import os
from collections.abc import Sequence

import ctxflow_otel
from langfuse import Langfuse, observe
from langfuse.openai import OpenAI
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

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


class DiscardExporter(SpanExporter):
    """Drops every span: ctxflow is the destination, Langfuse gets nothing."""

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Accept the batch."""
        return SpanExportResult.SUCCESS


Langfuse(public_key="unused", secret_key="unused", span_exporter=DiscardExporter())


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
