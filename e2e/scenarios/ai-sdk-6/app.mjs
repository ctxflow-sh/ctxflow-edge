// A Vercel AI SDK 6 agent with one tool, run against the model stub.
// Run it with `node --import @ctxflow/otel/register app.mjs`. The runner sets the model base URL,
// the exporter endpoint and headers, and the conversation and user of the run.
import { createOpenAI } from "@ai-sdk/openai";
import { conversation } from "@ctxflow/otel";
import { generateText, stepCountIs, tool } from "ai";
import { z } from "zod";

const openai = createOpenAI({
  baseURL: process.env.OPENAI_BASE_URL,
  apiKey: process.env.OPENAI_API_KEY,
});

const lookupPolicy = tool({
  description: "Find the policy text that answers a customer question.",
  inputSchema: z.object({ query: z.string() }),
  execute: async () => "The Aurora kettle comes with a two year limited warranty.",
});

const answer = await conversation(
  process.env.CTXFLOW_E2E_CONVERSATION,
  { endUserId: process.env.CTXFLOW_E2E_USER, turn: "support-bot" },
  async (turn) => {
    const question = "How long is the warranty on the Aurora kettle?";
    turn.setInput(question);
    const { text } = await generateText({
      model: openai("gpt-4o-mini"),
      system: "Answer from the policies.",
      prompt: question,
      tools: { lookup_policy: lookupPolicy },
      stopWhen: stepCountIs(5),
      experimental_telemetry: { isEnabled: true },
    });
    turn.setOutput(text);
    return text;
  },
);
console.log(answer);
