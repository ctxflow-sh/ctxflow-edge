"""Persistent observer state: the last snapshot of each observed system, in a SQLite file.

Systems are namespaced by the caller (`index:<name>`, later `source:<name>`). The file lives on a
volume of the worker. A poll writes its result in ONE transaction, after all its events were
exported, so a crash in between re-emits the poll (at least once; `ctxflow.observe.event_id` lets
the core dedupe). A missing file or a changed fingerprint scope means "no usable state": the
runner takes a new baseline (see `runner.py`).
"""

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Meta", "Queued", "Scalar", "StateStore", "Stored"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    system TEXT PRIMARY KEY, scope TEXT NOT NULL, polled_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entries (
    system TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
    version TEXT NOT NULL, attrs TEXT NOT NULL, PRIMARY KEY (system, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS adapter_set (
    kind TEXT NOT NULL, name TEXT NOT NULL, envelope TEXT NOT NULL, PRIMARY KEY (kind, name));
CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL);
"""


type Scalar = str | bool | int | float


@dataclass(frozen=True, slots=True)
class Queued:
    """An event written to the outbox: the span attributes and start time, fixed at write time."""

    start_ns: int
    attrs: Mapping[str, Scalar]


@dataclass(frozen=True, slots=True)
class Stored:
    """One entry of the last snapshot: what a delete event needs to say about it."""

    fingerprint: str
    version: str
    attrs: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Meta:
    """Baseline facts of one system: its fingerprint scope and when its last poll started."""

    scope: str
    polled_at: str


def _attrs(raw: object) -> dict[str, str]:
    """Validate the stored JSON of an entry: an object of strings."""
    parsed: object = json.loads(str(raw))
    if not isinstance(parsed, dict):
        raise ValueError("state entry attrs is not an object")
    out: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(value, str):
            raise ValueError("state entry attrs holds a non-string value")
        out[str(key)] = value
    return out


def _queued(raw: object) -> Queued:
    """Validate the stored JSON of an outbox event."""
    parsed: object = json.loads(str(raw))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("start_ns"), int):
        raise ValueError("outbox event is malformed")
    attrs = parsed.get("attrs")
    if not isinstance(attrs, dict):
        raise ValueError("outbox event has no attrs")
    out: dict[str, Scalar] = {}
    for key, value in attrs.items():
        if not isinstance(value, str | bool | int | float):
            raise ValueError("outbox attribute is not a scalar")
        out[str(key)] = value
    return Queued(int(parsed["start_ns"]), out)


class StateStore:
    """SQLite store of `{key: Stored}` per observed system, plus the outbox of undelivered events.

    A poll writes its snapshot and its events in ONE transaction; events leave the outbox only
    after the exporter took them, so a failure never loses an event (see `runner.py`).
    """

    def __init__(self, path: Path) -> None:
        """Open (and create) the file at `path`, creating its directory."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        """Close the file."""
        self._db.close()

    def meta(self, system: str) -> Meta | None:
        """Scope and last poll time of the saved baseline, or `None` if there is none."""
        row = self._db.execute(
            "SELECT scope, polled_at FROM meta WHERE system = ?", (system,)
        ).fetchone()
        return Meta(str(row[0]), str(row[1])) if row else None

    def load(self, system: str) -> dict[str, Stored]:
        """The saved snapshot of `system`."""
        rows = self._db.execute(
            "SELECT key, fingerprint, version, attrs FROM entries WHERE system = ?", (system,)
        )
        return {str(k): Stored(str(f), str(v), _attrs(a)) for k, f, v, a in rows}

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One transaction: commit on success, roll back on any error."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def replace(self, system: str, meta: Meta, entries: Mapping[str, Stored]) -> None:
        """Make `entries` the baseline of `system`. Call inside `transaction()`."""
        self._db.execute("DELETE FROM entries WHERE system = ?", (system,))
        self._set_meta(system, meta)
        self._upsert(system, entries.items())

    def apply(
        self, system: str, meta: Meta, removed: Iterable[str], upserts: Mapping[str, Stored]
    ) -> None:
        """Delete `removed` keys, upsert `upserts`, record the poll. Call inside `transaction()`."""
        self._db.executemany(
            "DELETE FROM entries WHERE system = ? AND key = ?", [(system, k) for k in removed]
        )
        self._set_meta(system, meta)
        self._upsert(system, upserts.items())

    def enqueue(self, events: Iterable[Queued]) -> None:
        """Append events to the outbox. Call inside the same `transaction()` as the snapshot."""
        self._db.executemany(
            "INSERT INTO outbox (payload) VALUES (?)",
            [
                (json.dumps({"start_ns": e.start_ns, "attrs": dict(e.attrs)}, sort_keys=True),)
                for e in events
            ],
        )

    def pending(self, limit: int) -> list[tuple[int, Queued]]:
        """The oldest `limit` undelivered events with their sequence numbers."""
        rows = self._db.execute("SELECT seq, payload FROM outbox ORDER BY seq LIMIT ?", (limit,))
        return [(int(seq), _queued(payload)) for seq, payload in rows]

    def ack(self, seqs: Iterable[int]) -> None:
        """Remove delivered events from the outbox."""
        with self.transaction():
            self._db.executemany("DELETE FROM outbox WHERE seq = ?", [(q,) for q in seqs])

    def save_adapters(self, kind: str, envelopes: Mapping[str, str]) -> None:
        """Replace the last good control plane adapters of `kind` (name -> envelope JSON text)."""
        with self.transaction():
            self._db.execute("DELETE FROM adapter_set WHERE kind = ?", (kind,))
            self._db.executemany(
                "INSERT INTO adapter_set VALUES (?, ?, ?)",
                [(kind, name, text) for name, text in envelopes.items()],
            )

    def saved_adapters(self, kind: str) -> list[str]:
        """Envelope JSON texts of the last good control plane adapters of `kind`."""
        rows = self._db.execute(
            "SELECT envelope FROM adapter_set WHERE kind = ? ORDER BY name", (kind,)
        )
        return [str(r[0]) for r in rows]

    def _set_meta(self, system: str, meta: Meta) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO meta VALUES (?, ?, ?)", (system, meta.scope, meta.polled_at)
        )

    def _upsert(self, system: str, entries: Iterable[tuple[str, Stored]]) -> None:
        self._db.executemany(
            "INSERT OR REPLACE INTO entries VALUES (?, ?, ?, ?, ?)",
            [
                (system, k, s.fingerprint, s.version, json.dumps(dict(s.attrs), sort_keys=True))
                for k, s in entries
            ],
        )
