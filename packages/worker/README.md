# ctxflow-edge-worker

The ctxflow worker that runs in your network. One process per role, chosen by subcommand. It never sends content to ctxflow: only ids, versions, hashes and scores. Python 3.12+. Normally you run the Docker image (`ctxflow-edge-worker`); the entry point is the same: `ctxflow-edge-worker <command>`.

| Command | What it does |
|---|---|
| `check` | Probes the core with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`: exit 0 when it answers and accepts the key, 1 otherwise (use it as a healthcheck; the collector health does not test the core) |
| `usage` | Receives the traces with text from your collector and scores whether each answer used the context items it retrieved. Emits `ctxflow.usage` spans |
| `observe index [--once] [--print-view [--adapter NAME]]` | Polls a Postgres/pgvector index through a view you review and emits one `index.change` span per chunk added, removed or changed (contracts C4 and C1) |
| `observe source [--once]` | Polls a directory or S3 bucket of original documents and emits one `source.version` span per document published, changed or removed (contract C6) |

`--once` polls once and exits (code 1 if a poll failed). `--print-view` prints the SQL of the view of each local `kind: index` adapter and exits; it needs no database. Without `--once` the observers run until `SIGTERM` or `SIGINT`, flush and exit 0. A bad setting exits with code 2 and a message on stderr. Logs are one JSON object per line on stderr, with counts and ids, never content.

Step-by-step with Docker compose (collector, observers, volumes): the quickstart, section "Observers: index and source". Full reference: the edge `README.md`, section "Edge worker".

## Settings (environment only)

Spans leave through the OpenTelemetry exporter: set `OTEL_EXPORTER_OTLP_ENDPOINT` (your collector, for example `http://collector:4318`). The worker always exports with custody on, whatever `CTXFLOW_CUSTODY` says: set `CTXFLOW_HMAC_KEY` (the same key as the collector) or its `ctxflow.usage` spans, which carry keyed chunk ids, are not emitted.

| Variable | Default | Meaning |
|---|---|---|
| `CTXFLOW_WORKER_LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error` |
| `CTXFLOW_WORKER_STATS_INTERVAL_S` | `30` | Seconds between stats log lines (`usage`) |

`usage` (`CTXFLOW_WORKER_USAGE_*`):

| Variable | Default | Meaning |
|---|---|---|
| `..._HOST`, `..._PORT` | `127.0.0.1`, `4319` | Receiver address. It has **no authentication** and receives raw prompts and documents: in a container set the host to `0.0.0.0` and never publish the port outside a private network |
| `..._THRESHOLD` | `0.2` | Score from which an item counts as used (at most 1) |
| `..._SETTLE_S` | `8` | Quiet time before a turn is scored |
| `..._IDLE_TIMEOUT_S` | `30` | A trace with no new span for this long is scored as incomplete |
| `..._BUFFER_TTL_S` | `300` | A trace older than this and still not ready is dropped |
| `..._BUFFER_MAX_TRACES`, `..._BUFFER_MAX_BYTES`, `..._BUFFER_MAX_TRACE_BYTES` | `1000`, 64 MiB, 8 MiB | Buffer limits |
| `..._MAX_BODY_BYTES` | 16 MiB | Largest request body |

`observe index` and `observe source` (`CTXFLOW_WORKER_OBSERVE_*`):

| Variable | Default | Meaning |
|---|---|---|
| `..._ADAPTERS` | `dir` | `dir` (local files) or `control` (the ctxflow core, signed) |
| `..._ADAPTERS_DIR` | required with `dir` | Folder with the adapter files (`*.yaml`, `*.yml`). Checked at every poll: a file that is added, changed or removed is loaded again; an invalid change is logged and the previous adapters keep running |
| `..._DSN_<CONNECTION>` | required per index connection | DSN of a role with `SELECT` on the view only |
| `..._SOURCE_<CONNECTION>` | required per source connection | Root of the source: a directory, or an S3 bucket name. S3 credentials, region and endpoint come from the standard `AWS_*` variables |
| `..._INTERVAL_S` | `60` | Seconds between polls |
| `..._STATE_PATH` | `observe-state.sqlite` (image: `/var/lib/ctxflow/observe-state.sqlite`) | SQLite state and event outbox. Use a volume, one per observer process. If it is lost the observer takes a new baseline (`resync`) |
| `..._ADAPTERS_POLL_S` | `60` | With `control`: seconds between polls of the core |
| `CTXFLOW_CORE_ENDPOINT`, `CTXFLOW_API_KEY` | required with `control` | Core base URL and environment API key (`GET /v1/adapters`) |
| `CTXFLOW_ADAPTER_PUBLIC_KEY` | required with `control` | Ed25519 public key that signs the adapters: PEM, or base64 of the 32 raw bytes (easier in an environment variable). The worker pins it; no key, no start |

`<CONNECTION>` is the `connection` name of the adapter in upper case: `connection: app` reads `CTXFLOW_WORKER_OBSERVE_DSN_APP`.

## Adapters

An adapter is a small YAML file: it names a connection and says what to read, and never holds a credential or code. It is validated against a JSON Schema (`ctxflow_semconv.adapter_schema()`). With `control` the worker applies only adapters whose Ed25519 signature matches the pinned key, and applies a change without a restart; a rejected adapter is logged and the previous version keeps running. With `dir` the files are not signed.

`kind: index` (needs `table`, `view`, `id_column`, `version_from` and the `c1` mapping of ctxflow keys to columns; at N2 also `text_column`):

```yaml
kind: index
name: kb_chunks
version: "1"
connection: app
level: N2
table: data_kb_chunks
view: ctxflow_observe_kb_chunks
id_column: node_id
text_column: text
version_from: {column: metadata_, path: [ctxflow.source_version]}
c1:
  ctxflow.source_id: {column: metadata_, path: [ctxflow.source_id]}
  ctxflow.source_version: {column: metadata_, path: [ctxflow.source_version]}
  ctxflow.source_hash: {column: metadata_, path: [ctxflow.source_hash]}
```

The worker reads the **view**, never the table. `observe index --print-view` prints its SQL: `DROP VIEW IF EXISTS` and `CREATE VIEW` in one transaction (not `CREATE OR REPLACE VIEW`, which fails when a column changes; the drop has no `CASCADE`) and a `GRANT SELECT ... TO <observer role>` line to run after it, because the drop removes the grants. Review it, run it as the table owner, and run it again after every change of the mapping. At level N2 the view adds `text_hash`, computed by your database; the chunk text never leaves it.

`kind: source` (`backend: dir|s3`, `level: N1|N2`, optional `prefix`, `include` globs and `id_without_suffix`):

```yaml
kind: source
name: policies
version: "1"
connection: policies       # root in CTXFLOW_WORKER_OBSERVE_SOURCE_POLICIES
backend: dir
level: N2                  # N2 adds the sha256 of each original, computed next to the source
include: ["*.md", "*.pdf", "*.docx"]
id_without_suffix: true
```

`ctxflow.source_id` of a document is its path relative to the root (and `prefix`), without the extension if `id_without_suffix: true`; it must equal the `ctxflow.source_id` your index and retriever use. At N1 only native metadata is read (S3 ETag, last modified and size; for a directory mtime and size), so a re-written file shows as changed and C6 stays `unknown`; use N2 for stale-context detection.

To tell the core that a retrieved item came from an outdated document, each item needs `ctxflow.source_hash` (sha256 of the original document as indexed): in the retriever metadata, or declared by the index adapter as above. Without it C6 is `unknown` (`no_item_hash`).

## Docker

Image: `ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0` (`linux/amd64`, `linux/arm64`). Built from a checkout: `docker build -f packages/worker/Dockerfile -t ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 .`

```sh
docker run --rm -v "$PWD/adapters:/adapters:ro" -e CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR=/adapters \
  ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 observe index --print-view

docker run -d --name observe-source \
  -e OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 \
  -e CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR=/etc/ctxflow/adapters \
  -e CTXFLOW_WORKER_OBSERVE_SOURCE_POLICIES=/data/policies \
  -v "$PWD/adapters:/etc/ctxflow/adapters:ro" -v "$PWD/policies:/data/policies:ro" \
  -v observe-source-state:/var/lib/ctxflow \
  ghcr.io/oscarrollo/ctxflow-edge-worker:0.2.0 observe source
```

The image runs as user 10001 and `/var/lib/ctxflow` is writable by it. License: Apache-2.0.
