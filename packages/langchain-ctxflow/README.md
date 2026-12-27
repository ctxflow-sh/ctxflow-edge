# langchain-ctxflow

[ctxflow](https://ctxflow.sh) middleware for LangChain agents. Add `CtxflowMiddleware` to `create_agent` and each run of the agent is a turn in ctxflow, with the agent name, the conversation, the end user, the question, the answer and the model and tool calls. No OpenTelemetry code and no launcher.

## Install

```sh
pip install langchain-ctxflow
```

Python 3.11+ and `langchain` 1.2.13 or later.

To try a development build, pin its version: `pip install langchain-ctxflow==X.Y.ZaN`. Do not use `pip install --pre`: it also takes pre-releases of every dependency, and the result may not import.

## Example

```sh
pip install langchain-ctxflow langchain-openai
export OPENAI_API_KEY=<your key>
export OTEL_SERVICE_NAME=support-bot
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<token>"
```

```python
from dataclasses import dataclass

from langchain.agents import create_agent
from langchain_ctxflow import CtxflowMiddleware
from langgraph.runtime import Runtime


@dataclass
class Context:
    user_id: str


def end_user(runtime: Runtime[Context]) -> str | None:
    return runtime.context.user_id


agent = create_agent(
    "openai:gpt-4o-mini",
    tools=[],
    name="support-bot",
    context_schema=Context,
    middleware=[CtxflowMiddleware(end_user_id=end_user)],
)

result = agent.invoke(
    {"messages": [{"role": "user", "content": "What is the refund window?"}]},
    {"configurable": {"thread_id": "conv-1"}},
    context=Context(user_id="user-42"),
)
```

`invoke`, `ainvoke`, `stream` and `astream` all work.

- **Agent name**: the `name` of `create_agent`.
- **Conversation**: the `thread_id` of the run. Runs with the same `thread_id` are one conversation.
- **End user**: `end_user_id`, see below.
- **Question and answer**: the text of the last human message and of the last AI message. If the agent has `response_format` and answers with no AI text, the answer is its `structured_response` as JSON. If the last question has no text (for example only an image), the turn has no question text, and ctxflow may show the raw input of the model call.

## Configuration

The middleware starts [`ctxflow-otel`](https://pypi.org/project/ctxflow-otel/), which reads the standard OpenTelemetry variables:

| Variable | Meaning |
|---|---|
| `OTEL_SERVICE_NAME` | The name of your service |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | A ctxflow collector, or the OTLP endpoint of ctxflow |
| `OTEL_EXPORTER_OTLP_HEADERS` | `Authorization=Bearer%20<token>`: the collector token, or the project key |
| `OTEL_SDK_DISABLED` | `true` turns telemetry off; the agent runs as usual |

`ctxflow-otel check` tells you if the endpoint and the key work.

If your app has its own OpenTelemetry SDK `TracerProvider`, set it with `trace.set_tracer_provider` before you create the middleware: ctxflow then adds its processors to it. Otherwise ctxflow installs its own provider, and a later one does not replace it. The middleware also works under `ctxflow-instrument` and after your own `ctxflow_otel.init()`.

## End user

`end_user_id` is optional. Give a text, or a function that gets the LangGraph `Runtime` of the run and returns the id, or None when there is no end user. A fixed text gives every run of that agent the same end user, so an agent shared by many users needs the function.

- The id is text of 1 to 256 characters, without surrounding spaces. If your function fails or returns something else, the agent runs as usual, no end user is written and one warning is logged.
- An end user set with `ctxflow_otel.conversation(...)` wins.
- In a sub-agent, give `CtxflowMiddleware` the same end user as the main agent, or none. With two different users, the turn shows none.
- The end user is written when the agent calls its model. Put `CtxflowMiddleware` first in the list, so that another middleware that answers without the model cannot skip it.

## What is sent

The text of prompts, answers, tool calls and errors is sent to ctxflow as it is, and so is the end user id. If the id is personal data (an email, for example), give a surrogate id.

To hide the text, set the OpenInference variables before the agent is created:

```sh
export OPENINFERENCE_HIDE_INPUTS=true
export OPENINFERENCE_HIDE_OUTPUTS=true
```

See [What is sent](https://docs.ctxflow.sh/data-and-privacy/what-is-sent/).

## LangGraph without `create_agent`

A `StateGraph` has no middleware. Use [`ctxflow-otel[langchain]`](https://pypi.org/project/ctxflow-otel/) instead: `ctxflow-instrument python app.py`, with no code.

## Documentation

[docs.ctxflow.sh](https://docs.ctxflow.sh). License: Apache-2.0.
