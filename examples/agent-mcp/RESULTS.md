# Example agent: validation and overhead results

Spec: M04 T7 (SMART 1-4). Test plan: none, validated by running the example. Reproduce from the
repo root (needs Go for the collector):

```sh
make collector
uv run python examples/agent-mcp/run_check.py   # both levels through the real collector
uv run python examples/agent-mcp/bench.py       # per-turn overhead
```

## The turn

`turn.py`: `agent.turn` span, `llm.plan` and `llm.answer` spans (no network; OpenInference keys
`input.value`, `llm.input_messages.0.message.content`, `output.value` and
`llm.output_messages.0.message.content`, the outputs set after the "generation"), and two MCP tool
calls (`lookup`), each producing a `tool.lookup` span in the server process. The prompt carries a
marker string (`SECRET-PROMPT-4711`) that must never reach the backend in clear. 5 spans per turn.

## Check: identity and custody (SMART 1, 2, 3)

Path: client + MCP server (stdio, separate processes) -> real `ctxflow-collector` (gateway config +
generated custody, `CTXFLOW_HMAC_KEY` set) -> stub as "core" (`stub.py`, all attributes to JSONL).
Both the SDK custody and the collector custody are active.

| | (a) 0 lines | (b) `--init` |
|---|---|---|
| Command | `ctxflow-instrument python client.py stdio` (server also under `ctxflow-instrument`) | `python client.py --init stdio` (server `--init`) |
| ctxflow lines added to the client | 0 | 2 (`ctxflow_otel.init()`, `ctxflow_otel.conversation(...)`) + 1 import |
| Turn spans at core (agent, llm x2, tool x2) | 5/5 | 5/5 |
| Spans with `session.id`, `gen_ai.conversation.id`, `user.id`, `ctxflow.turn` | 5/5 (100 %) | 5/5 (100 %) |
| Keys with `is_content_key` at core | 0 | 0 |
| Spans with the secret prompt in clear | 0 | 0 |
| `ctxflow.custody.*` keys at core (HMAC + length) | 28 | 28 |
| Result | PASS | PASS |

Notes:
- Level (a): ctxflow has no code in the client, so the application has to put the identity in the
  baggage itself. The example does it with the plain OTel baggage API (`baggage_identity()` in
  `client.py`); in (b) `conversation()` replaces that helper.
- Transport: the check runs stdio. The HTTP streamable transport is not part of the automated
  check (`client.py http` works with a server started by hand with `--http`).
- The MCP instrumentation creates no spans of its own, so every span at core is a turn span.

## Overhead per turn (SMART 4)

`bench.py`: the same turn in process, 3 rounds x 200 turns per mode (600 samples, after 30 warm-up
turns each round), modes in separate processes, alternating.

- no OTel: OTel API only (no-op tracer, no SDK, no instrumentation, no identity).
- ctxflow: `ctxflow_otel.init()` (identity, SDK custody with HMAC, `BatchSpanProcessor` ->
  OTLP/HTTP to the local stub) and `conversation()` per turn.

| metric | no OTel | ctxflow `init()` | delta ms | delta % |
|---|---|---|---|---|
| p50 | 2.066 ms | 2.342 ms | +0.276 | +13.3 % |
| p95 | 2.519 ms | 3.492 ms | +0.973 | +38.6 % |
| mean | 2.113 ms | 2.635 ms | +0.521 | +24.7 % |

Reading it: the turn here is 2 ms because the LLM is fake. In absolute terms ctxflow adds about
0.3 ms (p50) and 1 ms (p95) per turn of 5 spans; against a real LLM call (hundreds of ms) this is
below 1 %. The percentages are large only because the baseline is tiny. The p95 includes the
export work that the batch processor does in a background thread of the same process (GIL).

Limits of the benchmark:
- The MCP part uses the in-memory MCP transport (stable, no subprocess). That transport is not
  wrapped by the stdio/HTTP instrumentation, so the `_meta` propagation is not in this number.
  The propagation is validated by the check above (server spans carry the identity).
- Single machine, laptop CPU, no pinning; run-to-run noise of p95 is several tenths of a ms.

## Environment

- CPU: 12th Gen Intel(R) Core(TM) i7-12650H (16 threads)
- OS: Linux 7.1.8 (CachyOS), Python 3.12.13
- ctxflow-otel 0.0.0 (workspace), opentelemetry-sdk 1.45.2, mcp 1.30.0,
  openinference-instrumentation-mcp 1.3.3
- Collector: ctxflow-collector (OCB, collector v0.165.0)
