"""Wire and run `observe index`: poll each adapter, diff against the saved state, emit spans.

Baseline (`resync`). The observer needs a previous snapshot to tell what changed. When it has none
(first run, lost state file) or the adapter's scope changed (level, table, columns, C1 mapping or
connection), the new snapshot is the baseline: one `insert` per chunk that exists and, if an old
state is there, one `delete` per chunk that is gone, every event with `ctxflow.observe.resync=true`.
Their `observed_at` is only an upper bound of when the chunk appeared. No count-only marker is
emitted: the per-chunk events already say how many chunks the baseline holds and keep the history
of C4 complete. What changed while the state was missing cannot be known.

Delivery (transactional outbox). A poll writes its new snapshot and its events (with attributes and
event ids fixed) to the SQLite state in ONE transaction. The outbox is then delivered in checked
batches and each batch is deleted only after the exporter took it. Every poll drains the outbox
first; if that fails, no new snapshot is read, so no event is ever computed from a later state than
the one that produced it and none is lost. A batch exported but not yet deleted is sent again with
the same `ctxflow.observe.event_id`; the core dedupes. A genuine baseline after a lost state repeats
the event ids of an earlier baseline for chunks that did not change in between.
"""

import logging
import sqlite3
import threading
from datetime import UTC, datetime

import psycopg
from ctxflow_semconv import OBSERVE_TEXT_HASH, IndexOp

from ctxflow_edge_worker.config import ConfigError, ObserveConfig, WorkerConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.observe.adapter import Adapter, load_adapters
from ctxflow_edge_worker.observe.diff import Change, diff_snapshots
from ctxflow_edge_worker.observe.emit import (
    BATCH_SIZE,
    ExportError,
    IndexEvent,
    ObserveEmitter,
    PollContext,
    event_id,
    index_event,
    make_emitter,
    rfc3339,
)
from ctxflow_edge_worker.observe.index import IndexRow, connect_readonly, read_snapshot
from ctxflow_edge_worker.observe.state import Meta, Queued, StateStore, Stored
from ctxflow_edge_worker.observe.view import render_view

__all__ = ["poll_index", "print_views", "run_index"]

_log = logging.getLogger("ctxflow_edge_worker.observe")
_KIND = "index"


def system_name(adapter: Adapter) -> str:
    """Namespaced key of an adapter in the state file (`source:` is for the source observer)."""
    return f"{_KIND}:{adapter.name}"


def _stored(row: IndexRow) -> Stored:
    attrs = dict(row.c1)
    if row.text_hash is not None:
        attrs[OBSERVE_TEXT_HASH] = row.text_hash  # emitted with the C1 keys, kept for deletes
    return Stored(row.fingerprint, row.version, attrs)


def _changes(resync: bool, previous: dict[str, Stored], entries: dict[str, Stored]) -> list[Change]:
    """Events of a poll: a diff, or for a baseline every present chunk plus every vanished one."""
    if not resync:
        return diff_snapshots(
            {k: s.fingerprint for k, s in previous.items()},
            {k: s.fingerprint for k, s in entries.items()},
        )
    changes = [Change(k, IndexOp.INSERT) for k in entries]
    changes += [Change(k, IndexOp.DELETE) for k in previous.keys() - entries.keys()]
    return sorted(changes, key=lambda c: c.key)


def poll_index(
    adapter: Adapter, snapshot: dict[str, IndexRow], store: StateStore, ctx: PollContext
) -> int:
    """Write `snapshot` and its events to the state in ONE transaction. Returns the event count.

    The events go to the outbox with their attributes fixed (`observed_at`, `since`, event id);
    `drain` delivers them. Nothing is exported here.
    """
    system = system_name(adapter)
    entries = {key: _stored(row) for key, row in snapshot.items()}
    previous = store.load(system)
    changes = _changes(ctx.resync, previous, entries)
    queued: list[Queued] = []
    for change in changes:
        old, new = previous.get(change.key), entries.get(change.key)
        shown = old if change.op is IndexOp.DELETE else new
        if shown is None:
            continue
        prev = old.fingerprint if old and not ctx.resync else ""
        fresh = new.fingerprint if new else ""
        key = event_id(
            _KIND, adapter.name, change.key, change.op.value, ctx.since or "", prev, fresh
        )
        event = IndexEvent(change.key, change.op, shown.version, shown.attrs, key)
        queued.append(index_event(ctx, event))
    meta = Meta(adapter.scope, ctx.started_at)
    with store.transaction():
        store.enqueue(queued)
        if ctx.resync:
            store.replace(system, meta, entries)
        else:
            store.apply(
                system,
                meta,
                [c.key for c in changes if c.op is IndexOp.DELETE],
                {c.key: entries[c.key] for c in changes if c.op is not IndexOp.DELETE},
            )
    return len(queued)


def drain(store: StateStore, emitter: ObserveEmitter) -> int:
    """Deliver the outbox in batches, acknowledging each batch only after it was exported.

    Raises `ExportError` at the first failed batch; what is left stays for the next attempt.
    """
    sent = 0
    while batch := store.pending(BATCH_SIZE):
        emitter.send([event for _, event in batch])
        store.ack(seq for seq, _ in batch)
        sent += len(batch)
    return sent


def _poll_once(
    adapter: Adapter, config: ObserveConfig, store: StateStore, emitter: ObserveEmitter
) -> None:
    drain(store, emitter)  # events of earlier polls first; if this fails, no new snapshot
    started = datetime.now(UTC)
    with connect_readonly(config.dsn(adapter.connection)) as conn:
        snap = read_snapshot(conn, adapter)
    observed_at = datetime.now(UTC)  # after the read: the change is at or before this instant
    meta = store.meta(system_name(adapter))
    resync = meta is None or meta.scope != adapter.scope
    ctx = PollContext(
        index=adapter.name,
        level=adapter.level,
        observed_at=observed_at,
        since=meta.polled_at if meta else None,
        poll_interval_s=config.interval_s,
        config_version=adapter.config_version,
        resync=resync,
        started_at=rfc3339(started),
    )
    events = poll_index(adapter, snap.rows, store, ctx)
    drain(store, emitter)
    _log.info(
        "index polled",
        extra=log_fields(
            index=adapter.name,
            chunks=len(snap.rows),
            events=events,
            resync=resync,
            dropped_values=snap.dropped_values,
            duplicate_ids=snap.duplicate_ids,
        ),
    )


def print_views(config: ObserveConfig, only: str | None) -> int:
    """Print the view SQL of the adapters (all, or the one named `only`). Needs no database."""
    adapters = [a for a in load_adapters(config.adapters_dir) if only in (None, a.name)]
    if not adapters:
        raise ConfigError("no adapter to print")
    print("\n".join(render_view(a) for a in adapters))
    return 0


def run_index(
    worker: WorkerConfig, config: ObserveConfig, stop: threading.Event, once: bool
) -> int:
    """Poll every adapter until `stop` is set (or once). Exit code 1 if a poll failed in `once`."""
    adapters = load_adapters(config.adapters_dir)
    if not adapters:
        raise ConfigError(f"{config.adapters_dir}: no adapter files (*.yaml)")
    for adapter in adapters:
        config.dsn(adapter.connection)
    try:
        store = StateStore(config.state_path)
    except (OSError, sqlite3.Error) as exc:
        raise ConfigError(f"cannot open the state file {config.state_path}: {exc}") from exc
    emitter = make_emitter()
    failed = False
    _log.info(
        "observe index started",
        extra=log_fields(
            adapters=[a.config_version for a in adapters], interval_s=config.interval_s
        ),
    )
    try:
        while not stop.is_set():
            failed = False
            for adapter in adapters:
                try:
                    _poll_once(adapter, config, store, emitter)
                except ConfigError as exc:  # adapter rejected: the message names columns only
                    failed = True
                    _log.error(
                        "adapter rejected", extra=log_fields(index=adapter.name, reason=str(exc))
                    )
                except (psycopg.Error, sqlite3.Error, OSError, ExportError, ValueError) as exc:
                    failed = True
                    _log.error(
                        "index poll failed",
                        extra=log_fields(index=adapter.name, error=type(exc).__name__),
                    )
            if once:
                break
            stop.wait(config.interval_s)
    finally:
        emitter.shutdown()
        store.close()
    return 1 if failed else 0
