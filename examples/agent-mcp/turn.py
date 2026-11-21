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
PLAN = "call lookup('refund policy') then lookup('shipping time')"
QUERIES = ("refund policy", "shipping time")


def tool_result(query: str) -> str:
    """Canned answer of the `lookup` tool."""
    return f"result for {query!r}"


def answer_prompt() -> str:
    """Prompt of the final LLM call (question plus the tool results)."""
    results = " | ".join(tool_result(q) for q in QUERIES)
    return f"{QUESTION}\nTool results: {results}"


def answer_text() -> str:
    """Completion of the final LLM call."""
    refund, shipping = (tool_result(q) for q in QUERIES)
    return f"Refunds: {refund}. Shipping: {shipping}."


def expected_content() -> dict[str, list[dict[str, str]]]:
    """Content attributes this turn sets, per span name (a list: `tool.lookup` runs twice).

    The check uses it to verify the custody evidence (HMAC and byte length) of every key.
    """
    return {
        "agent.turn": [{"input.value": QUESTION, "output.value": answer_text()}],
        "llm.plan": [_llm_content(QUESTION, PLAN)],
        "llm.answer": [_llm_content(answer_prompt(), answer_text())],
        "tool.lookup": [{"input.value": q, "output.value": tool_result(q)} for q in QUERIES],
    }


def _llm_content(prompt: str, completion: str) -> dict[str, str]:
    return {
        "input.value": prompt,
        "llm.input_messages.0.message.content": prompt,
        "output.value": completion,
        "llm.output_messages.0.message.content": completion,
    }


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
        fake_llm("llm.plan", QUESTION, PLAN)
        for query in QUERIES:
            await call_tool(query)
        answer = fake_llm("llm.answer", answer_prompt(), answer_text())
        span.set_attribute("output.value", answer)
        return answer
