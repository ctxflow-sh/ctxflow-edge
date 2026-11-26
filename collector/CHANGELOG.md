# Changelog

All notable changes to the ctxflow collector distribution (`ghcr.io/oscarrollo/ctxflow-collector`). The distribution version is `dist.version` in `builder-config.yaml` and the image tag; the OpenTelemetry Collector version (OCB) is in the `gomod` lines and in the image label `dev.ctxflow.ocb.version`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.2.0] - YYYY-MM-DD

First release. Based on OpenTelemetry Collector (OCB) 0.165.0; built from upstream components plus one own Go module (`processors/usageprocessor`). `dist.version` is the ctxflow distribution version (0.2.0), not the OCB version.

### Added

- **Two configs (ADR-014).** The default, `config.gateway.yaml` alone (the image `CMD`, `/etc/ctxflow/config.yaml`): `memory_limiter` → `custody_guard` → `transform/legacy_markers` → `usage` (`ids: plain`) → `batch` → OTLP/HTTP to the core. Text and chunk ids reach the core as sent; `CTXFLOW_HMAC_KEY` is not needed. The custody config, `--config config.gateway.yaml --config generated/custody.yaml` (`/etc/ctxflow/custody.yaml` in the image), holds the whole custody overlay: `usage` with `ids: hmac`, `custody_ids`, the generated transform processors and `redaction/custody`. It needs `CTXFLOW_HMAC_KEY` (at least 32 bytes) and does not start without it. Use it with `CTXFLOW_CUSTODY=collector` in the app.
- **`usage` processor:** scores per trace how much of the retrieved context the answer used (`lexical-overlap-v1`, same algorithm, threshold and shared conformance vectors as the SDK) and emits the `ctxflow.usage` span, for third-party instrumentation (OpenInference, OTel GenAI, OpenLLMetry). Skips traces that already have a usage span; bounded memory (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); a turn whose text was stripped upstream gets `not_evaluated=no_text`. Setting `ids`: `plain` (ids as stored, no key) or `hmac` (keyed pseudonyms, the component default). `make collector-test` runs the vectors.
- **`custody_ids` processor (custody config):** replaces in place every retrieved document id (OpenInference documents and their reranker and input/output variants, OpenLLMetry `db.query.result.id` / `db.search.result.id`, resource attributes too) and our chunk id attributes by the keyed pseudonym `k:<key id>:<64 hex>` (the SDK `id_hash`); recomputes `ctxflow.retrieval.item_hashes` and the data and action hashes as keyed hashes from the text on the span, removes other unkeyed content hashes (also `ctxflow.source_hash` in document metadata), and turns content-derived labels into `k:<key id>:<12 hex>`. Values that carry the key id of the collector's key pass as keyed, so nothing is hashed twice (trust boundary: forging it is deliberate).
- **Custody chain** generated from the semconv dialect maps (`tools/custody_gen.py`): keyed HMAC and UTF-8 byte length of each content value, allow-listed JSON metadata, fail-closed write step; `db.query.text` and `db.statement` are content.
- **`custody_guard` processor** (default config): drops spans that declare `ctxflow.custody.mode=collector` (case-insensitive, trimmed; resource, scope or span), with a warning at most once a minute to load the custody config. Resources with `ctxflow.custody.applied=collector`, which the custody config sets, pass, so a custody collector can feed a default one.
- Markers of pre-release builds (`ctxflow.custody.ids`, `ctxflow.custody.hashes`) are never exported.
- Image `ghcr.io/oscarrollo/ctxflow-collector`: `linux/amd64` and `linux/arm64`, distroless, non-root, OCI labels `version`, `revision`, `source` and `dev.ctxflow.ocb.version`. The Go build cross-compiles on the builder platform.
- `make collector-run` (`CUSTODY=1` for the custody config) and `make collector-validate` (default config without a key, custody config with one).

### Notes

- Pre-release builds had an optional content route to an edge worker (`config.worker.yaml`, `/etc/ctxflow/worker.yaml`). The worker is retired (ADR-013) and the route is not in any release: a collector started with `--config=/etc/ctxflow/worker.yaml` does not start. To check that the core accepts the collector's key, run `ctxflow-otel check` with the same `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`.
