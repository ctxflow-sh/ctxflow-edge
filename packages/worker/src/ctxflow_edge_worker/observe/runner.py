"""Wire and run `observe index` and `observe source`: poll each adapter, diff, emit spans.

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
the same `ctxflow.observe.event_id`; the core dedupes. A baseline after a lost state gets new event
ids (anchored on its own poll time), so the core never drops it as a duplicate of an earlier one.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
from ctxflow_semconv import OBSERVE_TEXT_HASH, IndexOp

from ctxflow_edge_worker.config import ConfigError, ObserveConfig, WorkerConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.observe.adapter import (
    Adapter,
    SourceAdapter,
    load_adapters,
    load_source_adapters,
)
from ctxflow_edge_worker.observe.diff import Change, diff_snapshots
from ctxflow_edge_worker.observe.emit import (
    BATCH_SIZE,
    ExportError,
    IndexEvent,
    ObserveEmitter,
    PollContext,
    SourceEvent,
    event_id,
    index_event,
    make_emitter,
    rfc3339,
    source_event,
)
from ctxflow_edge_worker.observe.feed import ControlFeed, DirFeed, Feed, Kind
from ctxflow_edge_worker.observe.index import IndexRow, connect_readonly, read_snapshot
from ctxflow_edge_worker.observe.source import SourceError, read_source, s3_client
from ctxflow_edge_worker.observe.state import Meta, Queued, StateStore, Stored
from ctxflow_edge_worker.observe.view import render_view

__all__ = ["poll_index", "poll_source", "print_views", "run_index", "run_source"]

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

_log = logging.getLogger("ctxflow_edge_worker.observe")
_KIND = "index"
_SOURCE_KIND = "source"

type EventBuilder = Callable[[str, IndexOp, Stored, str], Queued]


def system_name(adapter: Adapter | SourceAdapter) -> str:
    """Namespaced key of an adapter in the state file (`index:<name>` or `source:<name>`)."""
    kind = _SOURCE_KIND if isinstance(adapter, SourceAdapter) else _KIND
    return f"{kind}:{adapter.name}"


def _stored(row: IndexRow) -> Stored:
    attrs = dict(row.c1)
    if row.text_hash is not None:
        attrs[OBSERVE_TEXT_HASH] = row.text_hash  # emitted with the C1 keys, kept for deletes
    return Stored(row.fingerprint, row.version, attrs)


def _changes(
    resync: bool, previous: Mapping[str, Stored], entries: Mapping[str, Stored]
) -> list[Change]:
    """Events of a poll: a diff, or for a baseline every present chunk plus every vanished one."""
    if not resync:
        return diff_snapshots(
            {k: s.fingerprint for k, s in previous.items()},
            {k: s.fingerprint for k, s in entries.items()},
        )
    changes = [Change(k, IndexOp.INSERT) for k in entries]
    changes += [Change(k, IndexOp.DELETE) for k in previous.keys() - entries.keys()]
    return sorted(changes, key=lambda c: c.key)


def poll_system(
    adapter: Adapter | SourceAdapter,
    entries: Mapping[str, Stored],
    store: StateStore,
    ctx: PollContext,
    build: EventBuilder,
) -> int:
    """Write `entries` and the events they cause to the state in ONE transaction.

    Returns the event count. `build(key, op, shown, event_id)` makes the outbox event of one
    change. The events go to the outbox with their attributes fixed (`observed_at`, `since`, event
    id); `drain` delivers them. Nothing is exported here.
    """
    system = system_name(adapter)
    kind = system.partition(":")[0]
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
        # Without a previous poll the anchor is this poll's own time, so a baseline after a lost
        # state never repeats the ids of an earlier one. Ids stay stable across redelivery because
        # the outbox stores them.
        anchor = ctx.since or rfc3339(ctx.observed_at)
        key = event_id(kind, adapter.name, change.key, change.op.value, anchor, prev, fresh)
        queued.append(build(change.key, change.op, shown, key))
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


def poll_index(
    adapter: Adapter, snapshot: dict[str, IndexRow], store: StateStore, ctx: PollContext
) -> int:
    """Write an index snapshot and its `index.change` events to the state. Returns the count."""

    def build(key: str, op: IndexOp, shown: Stored, event: str) -> Queued:
        return index_event(ctx, IndexEvent(key, op, shown.version, shown.attrs, event))

    return poll_system(adapter, {k: _stored(r) for k, r in snapshot.items()}, store, ctx, build)


def poll_source(
    adapter: SourceAdapter, entries: Mapping[str, Stored], store: StateStore, ctx: PollContext
) -> int:
    """Write a source snapshot and its `source.version` events to the state. Returns the count."""

    def build(key: str, op: IndexOp, shown: Stored, event: str) -> Queued:
        return source_event(ctx, SourceEvent(key, op, shown.version, shown.attrs, event))

    return poll_system(adapter, entries, store, ctx, build)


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


def _context(
    adapter: Adapter | SourceAdapter,
    meta: Meta | None,
    started: datetime,
    observed_at: datetime,
    interval_s: float,
) -> PollContext:
    """What the events of one poll share; a missing or other-scope state makes a baseline."""
    return PollContext(
        name=adapter.name,
        level=adapter.level,
        observed_at=observed_at,
        since=meta.polled_at if meta else None,
        poll_interval_s=interval_s,
        config_version=adapter.config_version,
        resync=meta is None or meta.scope != adapter.scope,
        started_at=rfc3339(started),
    )


def _poll_once(
    adapter: Adapter, config: ObserveConfig, store: StateStore, emitter: ObserveEmitter
) -> None:
    drain(store, emitter)  # events of earlier polls first; if this fails, no new snapshot
    started = datetime.now(UTC)
    with connect_readonly(config.dsn(adapter.connection)) as conn:
        snap = read_snapshot(conn, adapter)
    observed_at = datetime.now(UTC)  # after the read: the change is at or before this instant
    meta = store.meta(system_name(adapter))
    ctx = _context(adapter, meta, started, observed_at, config.interval_s)
    events = poll_index(adapter, snap.rows, store, ctx)
    drain(store, emitter)
    _log.info(
        "index polled",
        extra=log_fields(
            index=adapter.name,
            chunks=len(snap.rows),
            events=events,
            resync=ctx.resync,
            dropped_values=snap.dropped_values,
            duplicate_ids=snap.duplicate_ids,
        ),
    )


def _poll_source_once(
    adapter: SourceAdapter,
    config: ObserveConfig,
    store: StateStore,
    emitter: ObserveEmitter,
    client: S3Client | None,
) -> None:
    drain(store, emitter)  # events of earlier polls first; if this fails, no new snapshot
    started = datetime.now(UTC)
    system = system_name(adapter)
    meta = store.meta(system)
    usable = meta is not None and meta.scope == adapter.scope
    snap = read_source(
        adapter,
        config.source_root(adapter.connection),
        client,
        store.load(system) if usable else {},
    )
    observed_at = datetime.now(UTC)  # after the read: the change is at or before this instant
    ctx = _context(adapter, meta, started, observed_at, config.interval_s)
    events = poll_source(adapter, snap.entries, store, ctx)
    drain(store, emitter)
    _log.info(
        "source polled",
        extra=log_fields(
            source=adapter.name,
            documents=len(snap.entries),
            events=events,
            resync=ctx.resync,
            duplicate_ids=snap.duplicate_ids,
            vanished=snap.vanished,
        ),
    )


def print_views(config: ObserveConfig, only: str | None) -> int:
    """Print the view SQL of the adapters (all, or the one named `only`). Needs no database."""
    if config.adapters_dir is None:
        raise ConfigError(
            "--print-view reads local adapter files: set CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR"
        )
    adapters = [a for a in load_adapters(config.adapters_dir) if only in (None, a.name)]
    if not adapters:
        raise ConfigError("no adapter to print")
    print("\n".join(render_view(a) for a in adapters))
    return 0


type Adapters = Sequence[Adapter | SourceAdapter]
type Failures = list[tuple[str, str]]
type PollFn = Callable[[Adapters, StateStore, ObserveEmitter], Failures]


def _run_loop(
    make_feed: Callable[[StateStore], Feed],
    config: ObserveConfig,
    stop: threading.Event,
    poll: PollFn,
    *,
    once: bool,
) -> int:
    """Open the state and the emitter, then until `stop` is set (or once): refresh the adapters
    when the feed is due and `poll` them when the observer interval has passed; clean up.

    `poll` polls every adapter and returns the `(name, reason)` of those that failed. A control
    plane feed changes the adapter set between turns (hot apply); a poll always uses the set that
    was current when it started.
    """
    try:
        store = StateStore(config.state_path)
    except (OSError, sqlite3.Error) as exc:
        raise ConfigError(f"cannot open the state file {config.state_path}: {exc}") from exc
    emitter: ObserveEmitter | None = None
    failed = False
    try:
        feed = make_feed(store)
        emitter = make_emitter()
        _log.info(
            f"observe {feed.kind} started",
            extra=log_fields(
                adapters_from=config.adapters_source,
                adapters=[a.config_version for a in feed.refresh()],
                interval_s=config.interval_s,
            ),
        )
        next_poll = 0.0
        while not stop.is_set():
            adapters = feed.refresh()
            try:
                drain(store, emitter)  # whatever the adapter set is, pending events leave
            except (ExportError, sqlite3.Error) as exc:
                failed = True
                _log.error("outbox delivery failed", extra=log_fields(error=type(exc).__name__))
            if time.monotonic() >= next_poll:
                failures = poll(adapters, store, emitter)
                failed = bool(failures)
                next_poll = time.monotonic() + config.interval_s
            if once:
                failed = failed or bool(store.pending(1))
                break
            stop.wait(max(0.0, min(next_poll, feed.next_due) - time.monotonic()))
    finally:
        if emitter is not None:
            emitter.shutdown()
        store.close()
    return 1 if failed else 0


def run_index(
    worker: WorkerConfig, config: ObserveConfig, stop: threading.Event, once: bool
) -> int:
    """Poll every adapter until `stop` is set (or once). Exit code 1 if a poll failed in `once`."""

    def make_feed(store: StateStore) -> Feed:
        if config.adapters_source == "control":
            return ControlFeed(config, "index", store)

        def load(directory: Path) -> Adapters:
            adapters = _local_adapters(directory, "index")
            for adapter in adapters:
                config.dsn(adapter.connection)  # before the set replaces the running one
            return adapters

        return DirFeed("index", _local_dir(config), load)

    def poll(adapters: Adapters, store: StateStore, emitter: ObserveEmitter) -> Failures:
        failures: Failures = []
        for adapter in (a for a in adapters if isinstance(a, Adapter)):
            try:
                _poll_once(adapter, config, store, emitter)
            except ConfigError as exc:  # adapter rejected: the message names columns only
                failures.append((adapter.name, "rejected"))
                _log.error(
                    "adapter rejected", extra=log_fields(index=adapter.name, reason=str(exc))
                )
            except (psycopg.Error, sqlite3.Error, OSError, ExportError, ValueError) as exc:
                failures.append((adapter.name, type(exc).__name__))
                _log.error(
                    "index poll failed",
                    extra=log_fields(index=adapter.name, error=type(exc).__name__),
                )
        return failures

    return _run_loop(make_feed, config, stop, poll, once=once)


def run_source(
    worker: WorkerConfig, config: ObserveConfig, stop: threading.Event, once: bool
) -> int:
    """Poll every source adapter until `stop` is set (or once). Exit code 1 if a poll failed."""
    clients: list[S3Client] = []  # created when the first s3 adapter shows up (it may be hot)

    def make_feed(store: StateStore) -> Feed:
        if config.adapters_source == "control":
            return ControlFeed(config, "source", store)

        def load(directory: Path) -> Adapters:
            adapters = _local_adapters(directory, "source")
            for adapter in adapters:
                config.source_root(adapter.connection)  # before the set replaces the running one
            return adapters

        return DirFeed("source", _local_dir(config), load)

    def poll(adapters: Adapters, store: StateStore, emitter: ObserveEmitter) -> Failures:
        failures: Failures = []
        for adapter in (a for a in adapters if isinstance(a, SourceAdapter)):
            try:
                if adapter.backend == "s3" and not clients:
                    clients.append(s3_client())
                _poll_source_once(adapter, config, store, emitter, clients[0] if clients else None)
            except ConfigError as exc:
                failures.append((adapter.name, "rejected"))
                _log.error(
                    "adapter rejected", extra=log_fields(source=adapter.name, reason=str(exc))
                )
            except (sqlite3.Error, SourceError, OSError, ExportError, ValueError) as exc:
                failures.append((adapter.name, type(exc).__name__))
                _log.error(
                    "source poll failed",
                    extra=log_fields(source=adapter.name, error=type(exc).__name__),
                )
        return failures

    return _run_loop(make_feed, config, stop, poll, once=once)


def _local_dir(config: ObserveConfig) -> Path:
    """The local adapters directory; `ConfigError` if it is not set."""
    if config.adapters_dir is None:
        raise ConfigError("CTXFLOW_WORKER_OBSERVE_ADAPTERS_DIR is required")
    return config.adapters_dir


def _local_adapters(directory: Path, kind: Kind) -> Adapters:
    """The adapters of `kind` in a local directory; there must be at least one."""
    found: Adapters = (
        load_adapters(directory) if kind == "index" else load_source_adapters(directory)
    )
    if not found:
        raise ConfigError(f"{directory}: no {kind} adapter files (*.yaml)")
    return found
