// An OpenAI chat agent with one tool, traced by OpenLLMetry (Traceloop) and grouped in a
// conversation by @ctxflow/otel, run against the model stub.
// Run it with `node --import @ctxflow/otel/register app.mjs`. The runner sets the model base URL,
// the exporter endpoint and headers, and the conversation and user of the run.
import { conversation } from "@ctxflow/otel";
import { SpanStatusCode, trace } from "@opentelemetry/api";
import { registerInstrumentations } from "@opentelemetry/instrumentation";
import { OpenAIInstrumentation } from "@traceloop/instrumentation-openai";
import OpenAI from "openai";

const instrumentation = new OpenAIInstrumentation();
registerInstrumentations({ instrumentations: [instrumentation] });
// ES modules are not patched on import: instrument the class by hand (a CommonJS app needs no call).
instrumentation.manuallyInstrument(OpenAI);

const openai = new OpenAI({
  baseURL: process.env.OPENAI_BASE_URL,
  apiKey: process.env.OPENAI_API_KEY,
});

const TOOLS = [
  {
    type: "function",
    function: {
      name: "lookup_policy",
      description: "Find the policy text that answers a customer question.",
      parameters: {
        type: "object",
        properties: { query: { type: "string" } },
        required: ["query"],
      },
    },
  },
];

const tracer = trace.getTracer("support-bot");

/** Run a tool inside an `execute_tool` span: OpenLLMetry traces model calls only. */
async function runTool(name, call, fn) {
  return tracer.startActiveSpan(
    `execute_tool ${name}`,
    {
      attributes: {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.id": call.id,
      },
    },
    async (span) => {
      try {
        return await fn();
      } catch (error) {
        span.recordException(error);
        span.setStatus({ code: SpanStatusCode.ERROR });
        throw error;
      } finally {
        span.end();
      }
    },
  );
}

/** The tool: the policy text for a question. */
function lookupPolicy() {
  return "The Aurora kettle comes with a two year limited warranty.";
}

/** One turn: the model calls `lookup_policy`, then answers from its result. */
async function answer(question) {
  const messages = [
    { role: "system", content: "Answer from the policies." },
    { role: "user", content: question },
  ];
  const first = await openai.chat.completions.create({
    model: "gpt-4o-mini",
    messages,
    tools: TOOLS,
  });
  const message = first.choices[0].message;
  messages.push(message);
  for (const call of message.tool_calls ?? []) {
    messages.push({
      role: "tool",
      tool_call_id: call.id,
      content: await runTool("lookup_policy", call, lookupPolicy),
    });
  }
  const second = await openai.chat.completions.create({
    model: "gpt-4o-mini",
    messages,
    tools: TOOLS,
  });
  return second.choices[0].message.content ?? "";
}

const reply = await conversation(
  process.env.CTXFLOW_E2E_CONVERSATION,
  { endUserId: process.env.CTXFLOW_E2E_USER, turn: "support-bot" },
  async (turn) => {
    const question = "How long is the warranty on the Aurora kettle?";
    turn.setInput(question);
    const text = await answer(question);
    turn.setOutput(text);
    return text;
  },
);
console.log(reply);
