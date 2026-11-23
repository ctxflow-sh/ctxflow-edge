"""Wire and run `observe index`: poll each adapter, diff against the saved state, emit spans.

Resync. The observer needs a previous snapshot to tell what changed. When it has none (first run,
lost state file) or the adapter's fingerprint scope changed (level, table, columns or C1 mapping),
the new snapshot becomes the baseline and ONE `index.change` span with `ctxflow.observe.resync=true`
is emitted: no `op`, no `chunk_id`, `ctxflow.chunks.count` = chunks in the baseline. Inserts are not
emitted for rows that already existed, and whatever changed while the state was missing cannot be
known. Consumers treat the marker as a gap in the history of that index.

Delivery. A poll hands its spans to the exporter, waits for the flush and only then commits the
new state in one SQLite transaction. A crash in between re-emits that poll (at least once).
"""

import logging
import sqlite3
import threading
from datetime import UTC, datetime

import psycopg
from ctxflow_semconv import IndexOp

from ctxflow_edge_worker.config import ConfigError, ObserveConfig, WorkerConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.observe.adapter import Adapter, load_adapters
from ctxflow_edge_worker.observe.diff import diff_snapshots
from ctxflow_edge_worker.observe.emit import ObserveEmitter, PollContext, rfc3339
from ctxflow_edge_worker.observe.index import IndexRow, connect_readonly, read_snapshot
from ctxflow_edge_worker.observe.state import StateStore, Stored
from ctxflow_edge_worker.usage.emit import init_pipeline

__all__ = ["poll_index", "run_index"]

_log = logging.getLogger("ctxflow_edge_worker.observe")


class PollError(RuntimeError):
    """A poll could not finish; its state was not committed, so the next poll retries it."""


def _stored(row: IndexRow) -> Stored:
    return Stored(row.fingerprint, row.version, row.c1)


def poll_index(
    adapter: Adapter,
    snapshot: dict[str, IndexRow],
    store: StateStore,
    emitter: ObserveEmitter,
    ctx: PollContext,
) -> int:
    """Diff `snapshot` against the saved state, emit the spans, commit the state.

    Returns the number of changes emitted (0 for a baseline: its marker is not a change).
    """
    entries = {key: _stored(row) for key, row in snapshot.items()}
    if store.scope(adapter.name) != adapter.scope:
        emitter.index_resync(ctx, chunks=len(entries))
        if not emitter.flush():
            raise PollError("exporter did not take the resync marker")
        with store.transaction():
            store.replace(adapter.name, adapter.scope, rfc3339(ctx.observed_at), entries)
        return 0
    previous = store.load(adapter.name)
    changes = diff_snapshots(
        {k: s.fingerprint for k, s in previous.items()},
        {k: r.fingerprint for k, r in snapshot.items()},
    )
    for change in changes:
        source = previous[change.key] if change.op is IndexOp.DELETE else entries[change.key]
        emitter.index_change(
            ctx, chunk_id=change.key, op=change.op, version=source.version, c1=source.attrs
        )
    if changes and not emitter.flush():
        raise PollError("exporter did not take the events")
    with store.transaction():
        store.apply(
            adapter.name,
            [c.key for c in changes if c.op is IndexOp.DELETE],
            {c.key: entries[c.key] for c in changes if c.op is not IndexOp.DELETE},
        )
    return len(changes)


def _poll_once(
    adapter: Adapter, config: ObserveConfig, store: StateStore, emitter: ObserveEmitter
) -> None:
    started = datetime.now(UTC)
    ctx = PollContext(
        adapter.name, adapter.level, started, config.interval_s, adapter.config_version
    )
    with connect_readonly(config.dsn(adapter.connection)) as conn:
        snapshot = read_snapshot(conn, adapter)
    changes = poll_index(adapter, snapshot, store, emitter, ctx)
    _log.info(
        "index polled",
        extra=log_fields(index=adapter.name, chunks=len(snapshot), changes=changes),
    )


def run_index(
    worker: WorkerConfig, config: ObserveConfig, stop: threading.Event, once: bool
) -> int:
    """Poll every adapter until `stop` is set (or once). Exit code 1 if a poll failed in `once`."""
    adapters = load_adapters(config.adapters_dir)
    if not adapters:
        raise ConfigError(f"{config.adapters_dir}: no adapter files (*.yaml)")
    for adapter in adapters:
        config.dsn(adapter.connection)
        if adapter.level != "N1":
            raise ConfigError(f"adapter {adapter.name}: level {adapter.level} is not supported yet")
    try:
        provider = init_pipeline()
        emitter = ObserveEmitter(provider, provider.get_tracer("ctxflow.edge.observe"))
        store = StateStore(config.state_path)
    except (OSError, sqlite3.Error) as exc:
        raise ConfigError(f"cannot open the state file {config.state_path}: {exc}") from exc
    failed = False
    _log.info(
        "observe index started",
        extra=log_fields(
            adapters=[a.config_version for a in adapters], interval_s=config.interval_s
        ),
    )
    try:
        while not stop.is_set():
            for adapter in adapters:
                try:
                    _poll_once(adapter, config, store, emitter)
                except (psycopg.Error, sqlite3.Error, OSError, PollError) as exc:
                    failed = True
                    _log.error(
                        "index poll failed",
                        extra=log_fields(index=adapter.name, error=type(exc).__name__),
                    )
            if once:
                break
            failed = False
            stop.wait(config.interval_s)
    finally:
        provider.shutdown()
        store.close()
    return 1 if failed else 0
