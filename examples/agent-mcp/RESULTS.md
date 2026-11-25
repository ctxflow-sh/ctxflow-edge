# Example agent: validation and overhead results

Spec: M04 T7 (SMART 1-4). Test plan: none, validated by running the example. Reproduce from the
repo root (needs Go for the collector):

```sh
make collector
uv run python examples/agent-mcp/run_check.py   # 12 scenarios, exit code 1 on any failure
uv run python examples/agent-mcp/bench.py       # per-turn overhead
```

## The turn

`turn.py`: `agent.turn` span, `llm.plan` and `llm.answer` spans (no network; OpenInference keys
`input.value`, `llm.input_messages.0.message.content`, `output.value` and
`llm.output_messages.0.message.content`, the outputs set after the "generation"), and two MCP tool
calls (`lookup`), each producing a `tool.lookup` span in the server process (5 spans per turn).
The prompt carries a marker string (`SECRET-PROMPT-4711`) that must never reach the backend.

## Check: identity and custody (SMART 1, 2, 3)

Each scenario runs one turn with its own stub ("core"), collector (when used), output files and
conversation id. Paths:

- `direct`: app -> stub. SDK custody alone (SMART 3). The run below used the then default
  `CTXFLOW_CUSTODY=on`; since ADR-014 the default is `off` (text leaves) and `run_check.py` sets
  `on` explicitly.
- `collector`: app (`CTXFLOW_CUSTODY=on`) -> real `ctxflow-collector` (gateway config + generated
  custody config, `CTXFLOW_HMAC_KEY` set) -> stub. Both custodies active.
- `collector-only`: as `collector` but the apps run with `CTXFLOW_CUSTODY=collector`: proves the
  collector custody alone. (The run below used `CTXFLOW_CUSTODY=off`, then an alias of
  `collector`; since ADR-014 `off` means "text leaves" and `run_check.py` sets `collector`.)

Transports: stdio, and HTTP streamable (server started with `--http` on a free port). Levels: 0
lines (`ctxflow-instrument python client.py`, the server too) and `--init`.

A scenario passes only if, on what reaches the stub: exactly the 5 spans of the turn arrive in one
trace; every span carries the identity VALUES the client set (`session.id`, `gen_ai.conversation.id`
of that scenario, `user.id`, `ctxflow.turn`); no key is a content key (`is_content_key`, span and
event attributes); every content key the turn sets has `ctxflow.custody.hmac.<key>` (recomputed in
the check with the key) and `ctxflow.custody.len.<key>` (UTF-8 bytes); and the marker does not
appear in the raw decompressed OTLP request bytes (so status, event names, resource and scope are
covered too).

| scenario | spans | identity values | 1 trace | content keys | custody HMAC+len | marker in raw bytes | result |
|---|---|---|---|---|---|---|---|
| collector / stdio / 0 lines | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4227 B) | PASS |
| collector / stdio / --init | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4155 B) | PASS |
| collector / http / 0 lines | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4227 B) | PASS |
| collector / http / --init | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4155 B) | PASS |
| direct / stdio / 0 lines | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4225 B) | PASS |
| direct / stdio / --init | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4153 B) | PASS |
| direct / http / 0 lines | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4225 B) | PASS |
| direct / http / --init | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4153 B) | PASS |
| collector-only / stdio / 0 lines | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4227 B) | PASS |
| collector-only / stdio / --init | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4160 B) | PASS |
| collector-only / http / 0 lines | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4232 B) | PASS |
| collector-only / http / --init | 5/5 | 5/5 | yes | 0 | 5/5 | 0 (4160 B) | PASS |

Negative control: the same scenario run directly to the stub with `CTXFLOW_CUSTODY=collector` (then `off`) FAILS
(5 custody mismatches, content keys at core, marker found 5x in the raw bytes).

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
- The MCP instrumentation creates no spans of its own, so every span at core is a turn span.

## Overhead per turn (SMART 4)

`bench.py`: the same turn in process, 3 rounds x 200 turns per mode (600 samples per mode, 30
warm-up turns per round), each mode in its own process, alternating.

- no OTel: OTel API only (no-op tracer, no SDK, no instrumentation, no identity).
- ctxflow: `ctxflow_otel.init()` (identity, SDK custody with HMAC, `BatchSpanProcessor` ->
  OTLP/HTTP to a local stub) and `conversation()` per turn.

| metric | no OTel | ctxflow | delta ms | delta % | per-round range off / on (ms) |
|---|---|---|---|---|---|
| p50 | 1.950 ms | 2.193 ms | +0.243 | +12.5 % | 1.941-1.955 / 2.156-2.254 |
| p95 | 2.726 ms | 3.773 ms | +1.046 | +38.4 % | 2.561-2.961 / 3.079-3.950 |
| mean | 2.051 ms | 2.530 ms | +0.479 | +23.3 % | |

Process CPU per turn (all threads, including the final `force_flush`): no OTel 2.032 ms, ctxflow
2.549 ms, delta +0.518 ms. OTLP exports in the measured window: 3 per round (200 turns, 1000
spans).

Reading it: the turn is about 2 ms because the LLM is fake, so the percentages are large while the
absolute cost is about 0.25 ms (p50), 1.0 ms (p95) and 0.5 ms CPU per turn of 5 spans. Against a
real LLM call (hundreds of ms) this is below 1 %. The p95 differs more between rounds than p50
(ranges above); this run does not establish its cause.

Limits of the benchmark:
- The MCP part uses the in-memory MCP transport (stable, no subprocess). That transport is not
  wrapped by the stdio/HTTP instrumentation, so the `_meta` propagation is not in these numbers
  (it is validated by the check above).
- One machine, laptop CPU, no pinning.

## Environment

- CPU: 12th Gen Intel(R) Core(TM) i7-12650H (16 threads)
- OS: Linux 7.1.8 (CachyOS), Python 3.12.13
- ctxflow-otel 0.0.0 (workspace), opentelemetry-sdk 1.45.2, mcp 1.30.0,
  openinference-instrumentation-mcp 1.3.3
- Collector: ctxflow-collector (OCB, collector v0.165.0)
