# Changelog

All notable changes to the ctxflow collector distribution (`ghcr.io/oscarrollo/ctxflow-collector`). The distribution version is `dist.version` in `builder-config.yaml` and the image tag; the OpenTelemetry Collector version (OCB) is in the `gomod` lines and in the image label `dev.ctxflow.ocb.version`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Removed

- **Breaking: the worker route is gone (ADR-013).** `config.worker.yaml` (`/etc/ctxflow/worker.yaml` in the image), its `traces/worker` pipeline to the edge worker and its `usage.enabled: false` are removed: the `usage` processor always scores, and a collector started with `--config=/etc/ctxflow/worker.yaml` no longer starts. Remove that argument and the `worker` service. `make collector-run WITH_WORKER=1` and the endpoint check are gone. To check that the core accepts the collector's key, run `ctxflow-otel check` with the same `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`.

### Changed

- **Breaking: the default config passes the text (ADR-014).** `config.gateway.yaml` alone is `memory_limiter` → `usage` (`ids: plain`) → `batch`: text and chunk ids reach the core as sent, and `CTXFLOW_HMAC_KEY` is not needed. The image `CMD` loads only `/etc/ctxflow/config.yaml`.
- Custody is the custody config: `--config config.gateway.yaml --config generated/custody.yaml` (`/etc/ctxflow/custody.yaml` in the image), the same command as before. `generated/custody.yaml` now holds the whole custody overlay: `usage` with `ids: hmac` and the key, `custody_ids`, `redaction/custody`, the two transform processors and the traces pipeline. It needs `CTXFLOW_HMAC_KEY` and does not start without it. Use it with `CTXFLOW_CUSTODY=collector` in the app.
- `usage` processor: new setting `ids` (`plain`: chunk ids of the usage span as stored, no key; `hmac`: keyed pseudonyms, the component default).
- `make collector-run` runs the default config (`CUSTODY=1` for the custody config); `make collector-validate` validates the default config without a key and the custody config with one.
- Custody config, whatever the app's SDK mode (ADR-013 holds for everything that leaves it): `custody_ids` also pseudonymizes our chunk id attributes (`ctxflowIdKeys`), recomputes `ctxflow.retrieval.item_hashes` as the keyed text hash from the span's document text (or removes it), removes the other unkeyed content hashes (`contentHashKeys`, and `ctxflow.source_hash` in document metadata) and turns other content-derived labels in `ctxflow.source_id` / `ctxflow.source_version` into `k:<key id>:` + 12 hex of their HMAC. Before, an app with `CTXFLOW_CUSTODY=off` could send raw chunk ids and plain sha256 hashes through the custody config.
- Custody config: the data and action hashes are recomputed (keyed) from their source text on unmarked spans, else removed. `db.query.text` and `db.statement` are removed as content (generated custody chain).
- `custody_guard` processor (same module) in the default config: drops spans whose resource declares `ctxflow.custody.mode=collector`, with a warning at most once a minute to load the custody config. The custody config sets `ctxflow.custody.mode=collector` on every resource it exports.
- `custody_guard` matches `ctxflow.custody.mode` case-insensitively and trimmed, on the resource, the scope and the span, and lets through resources with `ctxflow.custody.applied=collector`. The custody config sets `ctxflow.custody.applied=collector`, so a custody collector can feed a collector with the default config.
- Custody config: a hash whose source text is on the span is always recomputed; item hashes only when the item text is still there. Trust boundary: a value that carries the key id of the collector's key passes as keyed (forging it is deliberate).
- Keyed format (ADR-014): the custody config recognizes values keyed with its key by their key id (`k:<key id>:<hex>`) instead of span markers; pseudonyms and recomputed hashes are prefixed the same way, relabelled labels are `k:<key id>:<12 hex>`, pseudonymizing is idempotent, and the usage span no longer carries a marker.
- Markers of earlier builds (`ctxflow.custody.ids`, `ctxflow.custody.hashes`) are never exported: the custody config removes them everywhere, the default config from span and span event attributes (`transform/legacy_markers`). Without a key, an unkeyed content-derived label is removed (as in the SDK), never replaced by `unversioned`.

## [0.2.0] - 2026-11-24

Based on OpenTelemetry Collector (OCB) 0.165.0.

### Added

- `custody_ids` processor (same module): the id of each retrieved document (`retrieval.documents.N.document.id`, reranker and input/output variants) is replaced in place by its HMAC-SHA256 under `CTXFLOW_HMAC_KEY` (the SDK `id_hash`), or removed without a key. The usage span carries the same pseudonyms in `chunk_ids` and `used_chunk_ids` and is not emitted without a key. A span the SDK marked (`ctxflow.custody.ids="hmac"`) is skipped, so ids are hashed exactly once; the id keys are the generated `idKeys` of the registry (OpenInference documents, OpenLLMetry `db.query.result.id` / `db.search.result.id`, resource attributes too); an id is a string as stored or an integer as its digits. The usage span is emitted only for turns that retrieved something. New `usage.hmac_key` and `custody_ids.hmac_key` settings in `config.gateway.yaml`.
- `usage` processor (Go, `processors/usageprocessor`, built in by `builder-config.yaml`): scores per trace how much of the retrieved context the answer used (`lexical-overlap-v1`, same algorithm, threshold and shared conformance vectors as the SDK) and emits the `ctxflow.usage` span, for third-party instrumentation (OpenInference, OTel GenAI, OpenLLMetry). It runs before the custody chain, which removes the text after it. Skips traces that already have a usage span; bounded memory (`max_traces`, `max_bytes`, `max_trace_bytes`, `ttl`); evicted traces are never scored. It does not compute item HMAC hashes. `make collector-test` runs the vectors.
- First published image: `linux/amd64` and `linux/arm64`, distroless, non-root. OCI labels `version`, `revision`, `source` and `dev.ctxflow.ocb.version`.
- Optional content route to the local edge worker (`config.worker.yaml`, held in the image as `/etc/ctxflow/worker.yaml`): a second traces pipeline with text for `ctxflow-edge-worker usage`, without custody on purpose. Off unless you add the third `--config`.
- Custody chain generated from the semconv dialect maps (keyed HMAC, lengths in UTF-8 bytes, fail-closed write step).

### Changed

- `config.gateway.yaml`: the traces pipeline is `memory_limiter` → `usage` → custody chain → `batch`. The image build also copies `collector/processors/usageprocessor`. `config.worker.yaml` turns `usage` off, so a trace is never scored twice.
- `dist.version` is the ctxflow distribution version (0.2.0), no longer the OCB version. The image build cross-compiles Go on the builder platform (no QEMU for the Go step).
