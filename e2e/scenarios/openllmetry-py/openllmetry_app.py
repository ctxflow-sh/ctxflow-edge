"""An agent instrumented with OpenLLMetry (Traceloop decorators and the OpenAI instrumentation).

Run it with `ctxflow-instrument python openllmetry_app.py`. ctxflow registers the OpenTelemetry
TracerProvider and exports to ctxflow. `Traceloop.init` finds that provider and adds its own
processor to it, so the decorators and the OpenAI instrumentation write to the same provider; its
exporter is a sink, because ctxflow is the one destination. The runner sets the model base URL, the
exporter endpoint and headers, and the conversation and user of the run.
"""

import json
import os
from collections.abc import Sequence

import ctxflow_otel
from openai import OpenAI
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from traceloop.sdk import Traceloop
from traceloop.sdk.decorators import agent, tool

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


class SinkExporter(SpanExporter):
    """Drops every span: Traceloop must have an exporter, ctxflow is the destination."""

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Accept the batch."""
        return SpanExportResult.SUCCESS


Traceloop.init(app_name="support-bot", exporter=SinkExporter(), disable_batch=True)


@tool(name="lookup_policy")
def lookup_policy(topic: str) -> str:
    """Return the policy text for a topic."""
    return POLICIES.get(topic, "No policy found.")


@agent(name="support-bot")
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
