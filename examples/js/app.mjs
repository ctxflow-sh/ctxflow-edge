// One RAG turn of a Node.js agent: a retriever span and an OpenAI call traced by OpenInference,
// grouped in a conversation by @ctxflow/otel. Run `npm start`, with the environment of the quickstart:
//   OTEL_EXPORTER_OTLP_ENDPOINT=<core URL>  OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer%20<api key>"
// Without OPENAI_API_KEY the app talks to a stub of the chat completions API on a local port.
import { createServer } from "node:http";
import { trace } from "@opentelemetry/api";
import { OpenAIInstrumentation } from "@arizeai/openinference-instrumentation-openai";
import { conversation } from "@ctxflow/otel";
import OpenAI from "openai";

const KB = [
  { id: "kb/shipping", text: "Shipping takes 3 to 5 days." },
  { id: "kb/warranty", text: "Two years." },
];

/** A stand-in for the OpenAI API, so the example needs no key. */
async function startStub() {
  const server = createServer((request, response) => {
    request.resume().on("end", () => {
      response.setHeader("content-type", "application/json");
      response.end(
        JSON.stringify({
          id: "chatcmpl-stub",
          object: "chat.completion",
          created: 0,
          model: "stub-model",
          choices: [
            {
              index: 0,
              finish_reason: "stop",
              message: { role: "assistant", content: "Shipping takes 3 to 5 days." },
            },
          ],
          usage: { prompt_tokens: 40, completion_tokens: 8, total_tokens: 48 },
        }),
      );
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return { server, url: `http://127.0.0.1:${server.address().port}/v1` };
}

const stub = process.env.OPENAI_API_KEY ? undefined : await startStub();
const openai = new OpenAI({ apiKey: process.env.OPENAI_API_KEY ?? "stub", baseURL: stub?.url });
// ES modules are not patched on import: instrument the class by hand (a CommonJS app needs no call).
new OpenAIInstrumentation().manuallyInstrument(OpenAI);

const tracer = trace.getTracer("my-rag-agent");

async function answer(question) {
  return tracer.startActiveSpan(
    "agent.turn",
    { attributes: { "openinference.span.kind": "AGENT" } },
    async (turn) => {
      tracer.startActiveSpan(
        "retrieve",
        { attributes: { "openinference.span.kind": "RETRIEVER", "input.value": question } },
        (span) => {
          KB.forEach((doc, i) => {
            span.setAttribute(`retrieval.documents.${i}.document.id`, doc.id);
            span.setAttribute(`retrieval.documents.${i}.document.content`, doc.text);
            span.setAttribute(`retrieval.documents.${i}.document.score`, 0.9 - i / 10);
          });
          span.end();
        },
      );
      const completion = await openai.chat.completions.create({
        model: "gpt-4o-mini",
        messages: [
          { role: "user", content: `${question}\n\n${KB.map((doc) => doc.text).join("\n")}` },
        ],
      });
      const reply = completion.choices[0]?.message.content ?? "";
      turn.setAttribute("input.value", question);
      turn.setAttribute("output.value", reply);
      turn.end();
      return reply;
    },
  );
}

const reply = await conversation("conv-js-1", { userId: "u1", turn: 0 }, () =>
  answer("How long does shipping take?"),
);
console.log(reply);
stub?.server.close();
