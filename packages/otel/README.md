# ctxflow-otel

ctxflow OpenTelemetry distribution for Python: identity from baggage and content custody (content never leaves the process) on top of the OpenTelemetry SDK. Install the instrumentations you need (OpenInference, Traceloop...) yourself.

## Quickstart

```sh
pip install ctxflow-otel         # or ctxflow-otel[mcp] to propagate identity through MCP
export OTEL_SERVICE_NAME=my-agent
export OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318   # a ctxflow collector, or ctxflow-core's OTLP endpoint
export CTXFLOW_HMAC_KEY=...      # optional: keeps a keyed hash of each content value instead of only its length
```

Three integration levels:

```sh
# 0 lines of code
ctxflow-instrument python app.py
```

```python
# 1 line: configures the SDK in process
import ctxflow_otel

ctxflow_otel.init()  # idempotent; returns the TracerProvider
```

```python
# Processors only: you own the TracerProvider
ctxflow_otel.attach(provider)
```

Identity: `with ctxflow_otel.conversation("conv-42", user_id="u1", turn=3): ...` puts it on every span started inside.

## Custody guarantee

With custody on (default, `CTXFLOW_CUSTODY=on`), prompts, completions, messages, document text and tool arguments and results never leave the process towards ctxflow: the value is removed and only its length in bytes (plus an HMAC-SHA256 if `CTXFLOW_HMAC_KEY` is set) is sent. User JSON such as `metadata` keeps only allowed keys. A span that cannot be redacted is dropped (fail closed). This holds at all three levels. Other exporters of the same provider are not changed: set the flags of your instrumentation too (OpenInference `OPENINFERENCE_HIDE_*`, Traceloop `TRACELOOP_TRACE_CONTENT=false`).

Apache-2.0. Source: https://github.com/OscarRoLlo/ctxflow-edge
