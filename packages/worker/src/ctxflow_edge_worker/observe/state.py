"""Persistent observer state: the last snapshot of each observed system, in a SQLite file.

The file lives on a volume of the worker. A poll writes its result in ONE transaction, after its
events were handed to the exporter, so a crash in between re-emits the poll (at least once); the
core stores events idempotently. A missing file or a changed fingerprint scope means "no usable
state": the runner takes a new baseline and marks it `resync` (see `runner.py`).
"""

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

__all__ = ["StateStore", "Stored"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    system TEXT PRIMARY KEY, scope TEXT NOT NULL, baselined_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entries (
    system TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
    version TEXT NOT NULL, attrs TEXT NOT NULL, PRIMARY KEY (system, key)) WITHOUT ROWID;
"""


@dataclass(frozen=True, slots=True)
class Stored:
    """One entry of the last snapshot: what a delete event needs to say about it."""

    fingerprint: str
    version: str
    attrs: Mapping[str, str]


class StateStore:
    """SQLite store of `{key: Stored}` per observed system (an index, later a source)."""

    def __init__(self, path: Path) -> None:
        """Open (and create) the file at `path`, creating its directory."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        """Close the file."""
        self._db.close()

    def scope(self, system: str) -> str | None:
        """Fingerprint scope of the saved baseline, or `None` if there is none."""
        row = self._db.execute("SELECT scope FROM meta WHERE system = ?", (system,)).fetchone()
        return str(row[0]) if row else None

    def load(self, system: str) -> dict[str, Stored]:
        """The saved snapshot of `system`."""
        rows = self._db.execute(
            "SELECT key, fingerprint, version, attrs FROM entries WHERE system = ?", (system,)
        )
        return {k: Stored(f, v, json.loads(a)) for k, f, v, a in rows}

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

    def replace(
        self, system: str, scope: str, baselined_at: str, entries: Mapping[str, Stored]
    ) -> None:
        """Make `entries` the baseline of `system`. Call inside `transaction()`."""
        self._db.execute("DELETE FROM entries WHERE system = ?", (system,))
        self._db.execute(
            "INSERT OR REPLACE INTO meta VALUES (?, ?, ?)", (system, scope, baselined_at)
        )
        self._upsert(system, entries.items())

    def apply(self, system: str, removed: Iterable[str], upserts: Mapping[str, Stored]) -> None:
        """Delete `removed` keys and upsert `upserts`. Call inside `transaction()`."""
        self._db.executemany(
            "DELETE FROM entries WHERE system = ? AND key = ?", [(system, k) for k in removed]
        )
        self._upsert(system, upserts.items())

    def _upsert(self, system: str, entries: Iterable[tuple[str, Stored]]) -> None:
        self._db.executemany(
            "INSERT OR REPLACE INTO entries VALUES (?, ?, ?, ?, ?)",
            [
                (system, k, s.fingerprint, s.version, json.dumps(dict(s.attrs), sort_keys=True))
                for k, s in entries
            ],
        )
