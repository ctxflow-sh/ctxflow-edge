# End-to-end scenarios

Each scenario runs a real framework app (for example a LlamaIndex agent) against a deterministic
model stub, with the ctxflow SDK exporting OTLP to a real ctxflow core in Docker. The runner then
reads the result through the core's public HTTP API and compares it with the scenario's
expectations. The conformance harness (`conformance/`) checks the spans an SDK exports; this one
checks what the core makes of them. The frameworks that have a scenario, with their pinned versions, are listed in the [root README](../README.md#supported-frameworks).

## Run

Needs Docker with Compose, `uv` and `uv sync --all-packages`. The core image is the public
`ghcr.io/ctxflow-sh/ctxflow-core:staging` (no login and no secret needed). To test another image, set the
environment variable `CTXFLOW_CORE_E2E_IMAGE`:

```sh
export CTXFLOW_CORE_E2E_IMAGE=ghcr.io/ctxflow-sh/ctxflow-core:<tag>   # optional
make e2e                          # every scenario: start the stack, provision, run, remove the stack
make e2e-scenario S=llamaindex    # one scenario
make e2e-up                       # keep a stack up between runs; `make e2e-down` removes it
```

`up` generates every secret and the host port (nothing is committed), starts Postgres, the roles,
the migrations and the core, then provisions an organization, a service key, a project and an
ingest key through the API. Each scenario run gets its own conversation key and end user, so runs
do not collide on a stack that stays up.

The runner prints only the failed checks (expected and actual values) and the app's own output.
It never prints the core log, keys or API responses, and it masks its secrets in GitHub Actions.

## Layout

```text
e2e/
  compose.yaml           the core stack
  ctxflow_e2e/__main__.py  up | down | test [scenario ...]
  ctxflow_e2e/           runner, core client, model stub
  scenarios/<name>/
    scenario.json        command, env, stub answers, optional setup commands
    expect.json          what the core must show
    <app and its own dependency manifest, with exact pins and a lock file>
```

## The model stub

`ctxflow_e2e/stub` serves provider APIs on a local port; the app gets the base URL in
`OPENAI_BASE_URL` (`http://127.0.0.1:<port>/openai/v1`) and `OPENAI_API_KEY=stub`. The OpenAI
provider answers chat completions (also streamed, with `stream_options.include_usage`), the
Responses API, embeddings and model listing. Answers come from `stub.openai` in `scenario.json`,
keyed by the model of the request:

```json
"stub": { "openai": {
  "gpt-4o-mini": { "tool_calls": [{ "name": "lookup", "arguments": { "q": "x" } }],
                   "usage": { "prompt_tokens": 40, "completion_tokens": 9 } },
  "gpt-4o-mini+tool_result": { "text": "The answer.", "usage": { "prompt_tokens": 88, "completion_tokens": 11 } }
} }
```

A request that ends with a tool result gets the `<model>+tool_result` entry when there is one, so
a tool round trip needs no state. Another provider is one module in `ctxflow_e2e/stub` that
implements `Provider` and one line in `PROVIDERS` in `server.py`.

## Add a scenario

1. Create `e2e/scenarios/<name>/` with the app and its own manifest, outside the root workspaces:
   Python as a uv project that depends on `packages/otel` and `packages/semconv` by path (commit
   `uv.lock`; run it with `uv run --frozen`), Node.js with its own `package.json` and lock file,
   PHP with its own `composer.json` and path repositories to the PHP packages it uses (`packages/otel-*`). Pin every direct
   dependency to an exact version.
2. Write `scenario.json`. The app environment has `OPENAI_BASE_URL`, `OPENAI_API_KEY`,
   `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` (the ingest key; the Node.js and PHP
   SDKs do not read `CTXFLOW_API_KEY`), `OTEL_SERVICE_NAME`, `CTXFLOW_E2E_CONVERSATION`,
   `CTXFLOW_E2E_USER` and `CTXFLOW_E2E_RUN` (the id of the run: put it in the ids of the sources
   an ingestion writes, so runs on one core do not share them). The app must put the conversation
   and the user on its turn (for example with `ctxflow_otel.conversation(...)`) and exit with
   code 0.
3. Write `expect.json`. It needs `conversations` or `ingestion` (or both). A malformed file (an
   unknown or missing required key) stops the run before the app starts. A field that is not
   listed is not checked.
   - `conversations`, `turns` and `tools` (all required; name and status of the tool calls) check
     the conversation read model, and optionally `model`, `tokensIn`, `tokensOut`, `status`, `agent`
     (a string, compared with the name of the agent), `question` and `answer` (strings, compared
     with the text of the turn) and `retrievalItems`. The conversation key and the end user are
     always checked.
   - `ingestion` checks the sources view of the core: `sources` is a list of `{id, liveChunks,
     op, indexUpToDate}` (`{run}` in an id is the run id; only `id` is required) and
     `deletedStillIndexed` is the number of sources of the run that were deleted and still have
     live chunks. Sources of other runs are ignored.
4. Node.js scenarios install the local SDK: `setup` commands may use `{semconv_tgz}` and
   `{otel_tgz}`, the packed `packages/semconv-js` and `packages/otel-js`
   (for example `["npm", "install", "--no-save", "{semconv_tgz}", "{otel_tgz}"]`).

## CI

The `e2e` job of `.github/workflows/ci.yml` pulls the public core image of the same branch:
`ghcr.io/ctxflow-sh/ctxflow-core:main` for `main` and release tags, `:staging` otherwise; the repository
variable `CTXFLOW_CORE_E2E_IMAGE` overrides it
(optional). It does not run for Dependabot pull requests. The job has Python (uv), Node.js 22 and PHP 8.4 (with `sockets`), so
scenarios of the three languages run there. The lock file of every Python scenario (each
`e2e/scenarios/*/pyproject.toml`) is checked with `uv lock --check`; `make lock` refreshes the lock
files of all the Python, Node.js and PHP scenarios.
