# ctxflow-otel

ctxflow OpenTelemetry distribution for Python: identity from baggage and content custody (content never leaves the process) on top of the OpenTelemetry SDK.

```sh
pip install ctxflow-otel            # add [mcp] for MCP context propagation
```

```python
import ctxflow_otel

ctxflow_otel.init()
```

Quickstart, configuration and the custody guarantee: https://github.com/OscarRoLlo/ctxflow-edge#ctxflow-otel-python. Apache-2.0.
