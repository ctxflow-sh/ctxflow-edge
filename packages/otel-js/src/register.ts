/**
 * Zero-code entry: `node --import @ctxflow/otel/register app.js`. Starts the SDK from the environment and flushes
 * at exit. It never stops the app, except for an invalid `CTXFLOW_*` value (a typo fails at start-up):
 * `OTEL_SDK_DISABLED=true` and a tracer provider that is already registered only run the app without ctxflow.
 */
import { ProviderConflictError, init, shutdown } from "./init.js";

function flush(): Promise<void> {
  return shutdown().catch((error: unknown) => {
    // An export error (core down, wrong key) is a warning, never a crash of the app.
    console.warn("ctxflow: the last spans were not exported:", error);
  });
}

if ((process.env["OTEL_SDK_DISABLED"] ?? "").trim().toLowerCase() !== "true") {
  try {
    init();
    process.once("beforeExit", () => void flush());
    // Only when the app has no handler of its own: flush, then let the signal take its default effect.
    for (const signal of ["SIGTERM", "SIGINT"] as const) {
      if (process.listenerCount(signal) > 0) continue;
      process.once(signal, () => {
        if (process.listenerCount(signal) > 0) return; // the app handles it (and may call shutdown())
        void flush().finally(() => process.kill(process.pid, signal));
      });
    }
  } catch (error) {
    if (!(error instanceof ProviderConflictError)) throw error;
    console.warn(`ctxflow: not started, the app runs without ctxflow. ${error.message}`);
  }
}
