/**
 * Zero-code entry: `node --import @ctxflow/otel/register app.js`. Starts the SDK from the environment and flushes
 * at exit. It never stops the app: any error from `init()` (an invalid `CTXFLOW_*` value, a tracer provider that
 * is already registered) logs one warning and the app runs without ctxflow. `OTEL_SDK_DISABLED=true` does nothing.
 */
import { init, shutdown } from "./init.js";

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
    const message = error instanceof Error ? error.message : String(error);
    console.warn(`ctxflow: not started, the app runs without ctxflow. ${message}`);
  }
}
