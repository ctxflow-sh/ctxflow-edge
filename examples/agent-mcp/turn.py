"""One deterministic agent turn, with no network LLM call: agent span, LLM-like spans, tool calls.

The LLM spans carry OpenInference content attributes (`input.value`, `llm.input_messages.*`,
`output.value` set after the "generation"), so the custody has something real to remove.
"""

from collections.abc import Awaitable, Callable

from opentelemetry import trace

tracer = trace.get_tracer("ctxflow.example.agent")

ToolCall = Callable[[str], Awaitable[str]]

# A marker inside the prompts: the check fails if it reaches the backend in clear.
SECRET = "SECRET-PROMPT-4711"
QUESTION = f"{SECRET} what is the refund policy and the shipping time?"


def fake_llm(name: str, prompt: str, completion: str) -> str:
    """Emulate one chat completion: an LLM span with content attributes and no network."""
    with tracer.start_as_current_span(name) as span:
        span.set_attribute("openinference.span.kind", "LLM")
        span.set_attribute("llm.model_name", "fake-model-1")
        span.set_attribute("input.value", prompt)
        span.set_attribute("llm.input_messages.0.message.role", "user")
        span.set_attribute("llm.input_messages.0.message.content", prompt)
        span.set_attribute("llm.token_count.prompt", len(prompt.split()))
        # Set late, as an instrumentation does once the response is complete.
        span.set_attribute("output.value", completion)
        span.set_attribute("llm.output_messages.0.message.content", completion)
        span.set_attribute("llm.token_count.completion", len(completion.split()))
    return completion


async def run_turn(call_tool: ToolCall) -> str:
    """Plan, two tool calls, answer. Returns the final answer."""
    with tracer.start_as_current_span("agent.turn") as span:
        span.set_attribute("openinference.span.kind", "AGENT")
        span.set_attribute("input.value", QUESTION)
        fake_llm("llm.plan", QUESTION, "call lookup('refund policy') then lookup('shipping time')")
        refund = await call_tool("refund policy")
        shipping = await call_tool("shipping time")
        answer = fake_llm(
            "llm.answer",
            f"{QUESTION}\nTool results: {refund} | {shipping}",
            f"Refunds: {refund}. Shipping: {shipping}.",
        )
        span.set_attribute("output.value", answer)
        return answer
