# Example agent: validation and overhead results

Spec: M04 T7 (SMART 1-4). Test plan: none, validated by running the example. Reproduce from the
repo root (needs Go for the collector):

```sh
make collector
uv run python examples/agent-mcp/run_check.py   # 8 scenarios, exit code 1 on any failure
uv run python examples/agent-mcp/bench.py       # per-turn overhead
```

## The turn

`turn.py`: `agent.turn` span, `llm.plan` and `llm.answer` spans (no network; OpenInference keys
`input.value`, `llm.input_messages.0.message.content`, `output.value` and
`llm.output_messages.0.message.content`, the outputs set after the "generation"), and two MCP tool
calls (`lookup`), each producing a `tool.lookup` span in the server process (5 spans per turn).
With mcp 2.x the MCP SDK adds its own spans (a client `MCP send ...` and a server span per request).
The prompt carries a marker string (`SECRET-PROMPT-4711`) that the check looks for at the backend.

## Check: identity and content (SMART 1, 2)

Each scenario runs one turn with its own stub ("core"), collector (when used), output files and
conversation id. Paths:

- `direct`: app -> stub.
- `collector`: app -> real `ctxflow-collector` (default gateway config) -> stub.

Transports: stdio, and HTTP streamable (server started with `--http` on a free port). Levels: 0
lines (`ctxflow-instrument python client.py`, the server too) and `--init`.

A scenario passes only if, on what reaches the stub: exactly the 5 spans of the turn arrive in one
trace (the spans of the mcp 2.x SDK are set apart: each `tools/call` appears once per side, in that
trace, with the client's identity); every span carries the identity VALUES the client set (`session.id`, `gen_ai.conversation.id`
of that scenario, `user.id`, `ctxflow.turn`); every content attribute the turn sets arrives with
its value as the app set it (ADR-016: the content leaves as it is); and the marker appears in the
raw decompressed OTLP request bytes.

| scenario | spans | identity values | 1 trace | content as set | marker in raw bytes | result |
|---|---|---|---|---|---|---|
| collector / stdio / 0 lines | 5/5 | 5/5 | yes | 5/5 | 5 (3275 B) | PASS |
| collector / stdio / --init | 5/5 | 5/5 | yes | 5/5 | 5 (3203 B) | PASS |
| collector / http / 0 lines | 5/5 | 5/5 | yes | 5/5 | 5 (3275 B) | PASS |
| collector / http / --init | 5/5 | 5/5 | yes | 5/5 | 5 (3203 B) | PASS |
| direct / stdio / 0 lines | 5/5 | 5/5 | yes | 5/5 | 5 (3273 B) | PASS |
| direct / stdio / --init | 5/5 | 5/5 | yes | 5/5 | 5 (3201 B) | PASS |
| direct / http / 0 lines | 5/5 | 5/5 | yes | 5/5 | 5 (3273 B) | PASS |
| direct / http / --init | 5/5 | 5/5 | yes | 5/5 | 5 (3201 B) | PASS |

Integration lines (counted with manual `# ctxflow` markers in the source, active only with
`--init`; the count is not computed from the code):

| | 0 lines (`ctxflow-instrument`) | `--init` |
|---|---|---|
| Client | 0 ctxflow-specific lines; the app propagates identity with the standard OTel baggage API (`baggage_identity()`) | 2 (`ctxflow_otel.init()`, `ctxflow_otel.conversation(...)`) + 1 import; `conversation()` replaces `baggage_identity()` |
| Server | 0 | 1 (`ctxflow_otel.init()`) + 1 import |

Notes:
- stdio needs glue in the client that is not a ctxflow integration line: `stdio_client` gives the
  child a minimal environment, so the client forwards the telemetry settings with
  `ctxflow_otel.mcp.child_env("agent-mcp-server")`. HTTP needs none.
- mcp 1.x: the instrumentation (`openinference-instrumentation-mcp`) creates no spans, so every span
  at core is a turn span. mcp 2.x: the SDK propagates and creates its own client and server spans;
  `instrument_mcp()` only adds the baggage on the server (the check sets those spans apart).

## Overhead per turn (SMART 4)

`bench.py`: the same turn in process (mcp 2.x in-memory client and server: 5 turn spans plus 4 MCP SDK
spans, which are no-ops in the no OTel mode), 3 rounds x 200 turns per mode (600 samples per mode, 30
warm-up turns per round), each mode in its own process, alternating.

- no OTel: OTel API only (no-op tracer, no SDK, no instrumentation, no identity).
- ctxflow: `ctxflow_otel.init()` (identity, `BatchSpanProcessor` ->
  OTLP/HTTP to a local stub) and `conversation()` per turn.

| metric | no OTel | ctxflow | delta ms | delta % | per-round range off / on (ms) |
|---|---|---|---|---|---|
| p50 | 0.463 ms | 1.114 ms | +0.651 | +140.7 % | 0.457-0.469 / 1.057-1.184 |
| p95 | 0.913 ms | 1.918 ms | +1.005 | +110.1 % | 0.839-0.987 / 1.710-1.925 |
| mean | 0.547 ms | 1.540 ms | +0.993 | +181.6 % | |

Process CPU per turn (all threads, including the final `force_flush`): no OTel 0.542 ms, ctxflow
1.587 ms, delta +1.045 ms. OTLP exports in the measured window: 4 per round (200 turns, 1800
spans).

Reading it: the turn is about 0.5 ms because the LLM is fake, so the percentages are large while the
absolute cost is about 0.7 ms (p50), 1.0 ms (p95) and 1.0 ms CPU per turn of 9 spans. Against a
real LLM call (hundreds of ms) this is below 1 %. The p95 differs more between rounds than p50
(ranges above); this run does not establish its cause.

Limits of the benchmark:
- The MCP part uses the in-memory MCP transport (stable, no subprocess). The mcp 2.x SDK spans and
  its `_meta` injection are in these numbers (they are native to the SDK); the stdio and HTTP
  transports are validated by the check above, not measured here.
- One machine, laptop CPU, no pinning.

## Environment

- CPU: 12th Gen Intel(R) Core(TM) i7-12650H (16 threads)
- OS: Linux 7.1.8 (CachyOS), Python 3.12.13
- ctxflow-otel 0.0.0 (workspace), opentelemetry-sdk 1.45.2, mcp 2.3.0,
  openinference-instrumentation-mcp 2.1.8 (not applied with mcp 2.x)
- Collector: ctxflow-collector (OCB, collector v0.165.0)
