/** Write attributes on the active span, with one diagnostic per helper when there is none to write on. */
import { diag, trace, type AnyValue } from "@opentelemetry/api";

const warned = new Set<string>();

/**
 * Set `attributes` on the active span. With no active span, or one that is not recording (for
 * example after `span.end()`), nothing is written and `diag.warn` says so once per `helper`.
 */
export function setOnActiveSpan(helper: string, attributes: Record<string, AnyValue>): void {
  const span = trace.getActiveSpan();
  if (span === undefined || !span.isRecording()) {
    if (!warned.has(helper)) {
      warned.add(helper);
      const why =
        span === undefined
          ? "there is no active span"
          : "the active span is not recording (it ended or was sampled out)";
      diag.warn(
        `ctxflow: ${helper} wrote nothing because ${why}. Call it inside the tool's execution, before the span ends.`,
      );
    }
    return;
  }
  span.setAttributes(attributes);
}
