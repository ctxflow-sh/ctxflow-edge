/** Zero-code entry: `node --import @ctxflow/otel/register app.js`. Reads the environment, starts the SDK, flushes at exit. */
import { init } from "./init.js";

const sdk = init();
process.once("beforeExit", () => {
  // An export error (core down, wrong key) is a warning, never a crash of the app.
  sdk.shutdown().catch((error: unknown) => {
    console.warn("ctxflow: the last spans were not exported:", error);
  });
});
