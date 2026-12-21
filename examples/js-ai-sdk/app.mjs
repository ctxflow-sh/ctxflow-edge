// One agent turn with the Vercel AI SDK 7: generateText calls one tool, then answers. The AI SDK spans
// (model call and tool call) come from @ai-sdk/otel and are grouped in a conversation by @ctxflow/otel.
// Run `node app.mjs` (or `npm start`) with:
//   OTEL_EXPORTER_OTLP_ENDPOINT=<core URL>  CTXFLOW_API_KEY=<api key>
// OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<api key>" (the quickstart) also works and wins over CTXFLOW_API_KEY.
// The model is OpenAI (OPENAI_API_KEY, and OPENAI_BASE_URL to change the API address). Without a key and
// without OPENAI_BASE_URL the app talks to a stub of the chat completions API on a local port.
// Optional: CTXFLOW_E2E_CONVERSATION and CTXFLOW_E2E_USER set the conversation id and the end-user id.
import { Buffer } from "node:buffer";
import { createServer } from "node:http";
import { OpenTelemetry } from "@ai-sdk/otel";
import { agentTurn, conversation, init, shutdown } from "@ctxflow/otel";
import { generateText, registerTelemetry, stepCountIs, tool } from "ai";
import { z } from "zod";

// @ai-sdk/openai reads OPENAI_BASE_URL when it is imported and rejects an empty value: treat empty as unset.
if (!process.env.OPENAI_BASE_URL) delete process.env.OPENAI_BASE_URL;
const { createOpenAI } = await import("@ai-sdk/openai");

// The SDK reads the standard OTEL_EXPORTER_OTLP_* variables, not CTXFLOW_API_KEY: send that key as the OTLP header.
if (process.env.CTXFLOW_API_KEY && !process.env.OTEL_EXPORTER_OTLP_HEADERS) {
  process.env.OTEL_EXPORTER_OTLP_HEADERS = `Authorization=Bearer%20${process.env.CTXFLOW_API_KEY}`;
}
// Once at start-up, before any AI SDK call: the OTel pipeline of @ctxflow/otel, then the AI SDK integration
// (every AI SDK call then emits OTel GenAI spans).
init();
registerTelemetry(new OpenTelemetry());

/** A stand-in for the OpenAI API, so the example needs no key: first a tool call, then the final text. */
async function startStub() {
  const server = createServer((request, response) => {
    const chunks = [];
    request.on("data", (chunk) => chunks.push(chunk));
    request.on("end", () => {
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
      const toolDone = body.messages.some((message) => message.role === "tool");
      const message = toolDone
        ? { role: "assistant", content: "Shipping takes 3 to 5 days." }
        : {
            role: "assistant",
            content: null,
            tool_calls: [
              {
                id: "call_1",
                type: "function",
                function: {
                  name: "lookupPolicy",
                  arguments: JSON.stringify({ topic: "shipping" }),
                },
              },
            ],
          };
      response.setHeader("content-type", "application/json");
      response.end(
        JSON.stringify({
          id: "chatcmpl-stub",
          object: "chat.completion",
          created: 0,
          model: "stub-model",
          choices: [{ index: 0, finish_reason: toolDone ? "stop" : "tool_calls", message }],
          usage: toolDone
            ? { prompt_tokens: 62, completion_tokens: 8, total_tokens: 70 }
            : { prompt_tokens: 40, completion_tokens: 14, total_tokens: 54 },
        }),
      );
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return { server, url: `http://127.0.0.1:${server.address().port}/v1` };
}

const POLICIES = { shipping: "Shipping takes 3 to 5 days.", warranty: "Two years." };

const lookupPolicy = tool({
  description: "Look up a store policy by topic.",
  inputSchema: z.object({ topic: z.enum(["shipping", "warranty"]) }),
  execute: async ({ topic }) => POLICIES[topic],
});

const stub =
  process.env.OPENAI_API_KEY || process.env.OPENAI_BASE_URL ? undefined : await startStub();
const openai = createOpenAI({
  apiKey: process.env.OPENAI_API_KEY || "stub",
  baseURL: process.env.OPENAI_BASE_URL || stub?.url,
});

async function answer(question) {
  return agentTurn("my-support-agent", async (turn) => {
    const result = await generateText({
      model: openai.chat("gpt-4o-mini"),
      tools: { lookupPolicy },
      stopWhen: stepCountIs(3),
      prompt: question,
    });
    turn.setInput(question);
    turn.setOutput(result.text);
    return result.text;
  });
}

try {
  const reply = await conversation(
    process.env.CTXFLOW_E2E_CONVERSATION ?? "conv-js-ai-sdk-1",
    { endUserId: process.env.CTXFLOW_E2E_USER ?? "u1", title: "Shipping question" },
    () => answer("How long does shipping take?"),
  );
  console.log(reply);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  stub?.server.close();
  await shutdown(); // flush the batch before exit
}
