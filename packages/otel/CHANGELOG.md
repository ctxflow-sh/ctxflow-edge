# Changelog

All notable changes to `ctxflow-otel`. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [0.2.0] - 2026-11-26

First release. Requires Python 3.12+ and `ctxflow-semconv>=0.2,<0.3`.

### Added

- **Three integration levels** with one code path (`CtxflowConfigurator`): `ctxflow-instrument python app.py` (OpenTelemetry distro and configurator, no code), `init()` (one line) and `attach(provider)` (processors only, for a provider you own). Identity from baggage on every span (`IdentityProcessor`) and the `conversation()` helper. The `[mcp]` extra propagates trace context and baggage in MCP `params._meta`.
- **No custody (ADR-016).** Prompts, answers, chunk text, tool results and exceptions leave as the app wrote them; chunk ids leave as the vector store holds them and content hashes are plain sha256 (no key, no `k:<key id>:` values). If your data must not leave your network, run ctxflow self-hosted. `CTXFLOW_CUSTODY` and `CTXFLOW_HMAC_KEY` are ignored, with one warning per process. The exporter is `ctxflow_otel.export.ItemIdentityExporter`: it adds the read-side item identity to retrieval spans and passes everything else as it is.
- **Usage analytics in the SDK (ADR-013, signal S7):** `UsageProcessor` scores each turn when its local root span ends (`lexical-overlap-v1`, threshold 0.2, `CTXFLOW_USAGE_THRESHOLD`) from the answer and the retrieved items' text, and emits a `ctxflow.usage` span with ids and scores only. Items come from retriever spans (OpenInference, OTel GenAI) and from the result of a marked retrieval tool call (`ctxflow.retrieval.tool` or `CTXFLOW_USAGE_RETRIEVAL_TOOLS`, a JSON list of `{id, text}`). It runs off the app thread, is fork-safe, and is installed unless `CTXFLOW_USAGE=off`. Public pure modules `ctxflow_otel.usage.score`, `.extract` and `.evaluate`, pinned by the conformance vectors of `ctxflow-semconv`.
- **Read-side item identity:** a retrieval span gets `ctxflow.retrieval.item_ids`, `item_hashes` and `item_verifiable`, measured before any reranker or compressor. The text hash (`ctxflow_otel.text`) normalizes with Unicode NFC, one space per whitespace run and trim.
- **Ingestion extras** `[llamaindex]`, `[docling]` and `[unstructured]`: `ingest.*` spans, C1 chunk metadata (`source_id`, `source_version`, `source_hash` of the original bytes, `chunker_version`, `id_mode`), `ctxflow.chunks.ids` and `ctxflow.chunks.text_hashes` (the same hash as the read side), and deterministic chunk ids with `CTXFLOW_DETERMINISTIC_IDS=on` (a random document id is made content-addressed by the sha256 of its text). Helpers `ctxflow_otel.source_hash(data)` and `ctxflow_otel.content_hash(text)` (plain sha256).
- **`ctxflow-otel check`** (also `python -m ctxflow_otel check`): checks one host's setup, one line per check, exit code 1 if any failed: the `CTXFLOW_*` config; the OTLP traces endpoint (with its headers and TLS files) is the core and accepts the key, or another endpoint (your collector) accepts an empty OTLP request; with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY`, the core accepts the collector's key. Redirects are never followed, each probe has a 10 s deadline and sends a `ctxflow-otel/<version>` user agent.

### Notes

- Pre-release builds had a separate edge worker (`ctxflow-edge-worker`: usage service, observers, signed adapters, `check`). It is retired (ADR-013) and not part of any release: usage is scored by this SDK and by the collector, and `check` is the command above.
