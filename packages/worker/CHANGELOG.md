# Changelog

All notable changes to `ctxflow-edge-worker`. It is not published on PyPI: the container image `ghcr.io/oscarrollo/ctxflow-edge-worker` carries the version as its tag. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Changed

- Internal: the usage emitter uses `CustodyMode.ON` and `Hashing` of `ctxflow-otel` (ADR-014 API). The worker still exports with custody on.

## [0.2.0] - 2026-11-24

### Changed

- The usage scoring, extraction and turn evaluation live in `ctxflow-otel` now (the SDK scores usage itself, ADR-013); the worker imports them. Same results. Its own SDK pipeline runs with `usage` off. The `usage` subcommand stays for third-party instrumentation until the collector processor replaces it.

### Added

- A turn it cannot evaluate because its text was removed before the worker (SDK custody on) is reported to the core as a `ctxflow.usage` span with `ctxflow.usage.not_evaluated=no_text` and `ctxflow.usage.skipped_items` (no scores, no method, no text). `/healthz` counts them as `not_evaluated` (they no longer add to `skipped`).
- `ctxflow-edge-worker check`: probes the core with `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` (healthcheck: unreachable core, rejected key or an endpoint that is not the core exit 1). The compose example uses it as the `worker` healthcheck.
- The warning for spans without text names `CTXFLOW_CUSTODY=collector` (the SDK setting that lets the text reach your collector; see ctxflow-otel).
- `usage` subcommand: OTLP receiver that scores, inside your network, whether the agent used the retrieved context (`lexical-overlap-v1`), with a bounded trace buffer. Only ids and scores leave the worker.
- `observe index`: index observer (signal S4) for a Postgres/pgvector table through a view you review, at levels N1 and N2; SQLite state with resync baseline, transactional outbox, `--print-view`.
- `observe source`: source observer (signal S10) for a directory or an S3 bucket, at levels N1 and N2 (`source.version` spans).
- Adapters from the control plane, signed and applied without restart; local adapters reload when a file changes.
- Container image: Python slim, non-root user 10001, `/var/lib/ctxflow` writable as the default observer state path. OCI labels (`version`, `revision`, `source`). Images for `linux/amd64` and `linux/arm64`.

### Fixed

- `--print-view` drops and recreates the view in one transaction (a failed `CREATE` keeps the old view).
- Reloaded local adapters validate their connections before they apply; undecodable files do not stop the observer; failed reloads retry.
- Control plane: a rejected entry is never read as a removal; the ETag of a response with a rejected adapter is not kept; deeply nested JSON counts as a failed fetch.
- Baseline event ids anchor on the poll time, so a re-baseline is not deduplicated; the table and id column belong to the baseline scope.
- Source observer: an unreadable folder fails the poll; an S3 object deleted between list and download is tolerated; `LastModified` is part of the S3 N1 fingerprint.
