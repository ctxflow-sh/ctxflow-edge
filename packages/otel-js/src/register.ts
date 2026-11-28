/** Zero-code entry: `node --import @ctxflow/otel/register app.js`. Reads the environment, starts the SDK, flushes at exit. */
import { init } from "./init.js";

const sdk = init();
process.once("beforeExit", () => {
  void sdk.shutdown();
});
