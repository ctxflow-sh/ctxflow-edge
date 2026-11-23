"""Read the id, version and C1 keys of an index from its reviewed view (levels N1 and N2).

Adapters are untrusted input (they will arrive over the network). The observer reads only a VIEW
that the customer reviewed and granted (`view.py` generates it): the role has no privilege on the
base table, so no adapter can reach chunk text. Before reading, the view is checked in the catalog
(it is a view, its columns are text) and every value read is capped.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

import psycopg
from psycopg import sql

from ctxflow_edge_worker.config import ConfigError
from ctxflow_edge_worker.observe.adapter import Adapter, C1Mapping
from ctxflow_edge_worker.observe.view import TEXT_HASH_COLUMN, view_columns

__all__ = ["IndexRow", "Snapshot", "check_adapter", "connect_readonly", "read_snapshot"]

_FETCH_SIZE = 2000
_CONNECT_TIMEOUT_S = 10
_STATEMENT_TIMEOUT_MS = 60_000
_REGEX_TIMEOUT_S = 0.05
MAX_VALUE_CHARS: Final = 256
_TYPE_ARGS: Final = re.compile(r"\(.*\)")  # `character varying(255)` -> `character varying`
_VIEW_KINDS: Final = frozenset({"v", "m"})
_TEXT_TYPES: Final = frozenset({"text", "character varying", "character"})
_SHA256_HEX: Final = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class IndexRow:
    """What the observer knows of one chunk. `fingerprint` is the unit of change detection."""

    version: str
    c1: Mapping[str, str]
    fingerprint: str
    text_hash: str | None = None  # level N2 only


@dataclass(slots=True)
class Snapshot:
    """Result of one read: the rows plus what was dropped to keep it safe."""

    rows: dict[str, IndexRow] = field(default_factory=dict)
    dropped_values: int = 0  # over the length cap, not a scalar, regex timeout or no match
    duplicate_ids: int = 0  # rows that repeated an id (the smallest fingerprint wins)


def connect_readonly(dsn: str) -> psycopg.Connection:
    """Open a connection that cannot write, reports timestamps in UTC and has time limits."""
    options = f"-c timezone=UTC -c statement_timeout={_STATEMENT_TIMEOUT_MS}"
    conn = psycopg.connect(dsn, options=options, connect_timeout=_CONNECT_TIMEOUT_S)
    conn.read_only = True
    return conn


def _relation(name: str) -> sql.Composable:
    return sql.SQL(".").join(sql.Identifier(part) for part in name.split("."))


def _quoted(name: str) -> str:
    """`schema.view` as a quoted identifier string that `to_regclass` resolves."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in name.split("."))


def _column_types(conn: psycopg.Connection, view: str) -> dict[str, str]:
    """`{column: data_type}` of the ONE relation the SELECT will read, which must be a view.

    The relation is resolved first with `to_regclass`, which follows the same `search_path` as the
    SELECT, and only its own columns are inspected: same-named relations in other schemas never mix.
    """
    found = conn.execute(
        "SELECT oid, relkind FROM pg_class WHERE oid = to_regclass(%s)", (_quoted(view),)
    ).fetchone()
    if found is None:
        raise ConfigError(f"view {view!r} not found or not readable")
    if found[1] not in _VIEW_KINDS:
        raise ConfigError(f"{view!r} is not a view: the observer reads reviewed views only")
    rows = conn.execute(
        "SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute "
        "WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped",
        (found[0],),
    ).fetchall()
    return {str(r[0]): _TYPE_ARGS.sub("", str(r[1])) for r in rows}


def check_adapter(types: Mapping[str, str], adapter: Adapter) -> None:
    """Reject a view that is not shaped like the generated one. Raises `ConfigError`.

    Defence in depth (the customer reviewed the view): every column the observer reads exists and
    is text, so no JSON, vector or binary column can be read even if the view holds one.
    """
    wanted = ["id", "version", *view_columns(adapter).values()]
    if adapter.level == "N2":
        wanted.append(TEXT_HASH_COLUMN)
    for column in wanted:
        kind = types.get(column)
        if kind is None:
            raise ConfigError(f"adapter {adapter.name}: view column {column!r} not found")
        if kind not in _TEXT_TYPES:
            raise ConfigError(f"adapter {adapter.name}: view column {column!r} is {kind}, not text")


def _query(adapter: Adapter, aliases: Mapping[str, str]) -> sql.Composed:
    """`SELECT id, version, <C1 columns> FROM view`: plain columns, resolved by the view."""
    names = ["id", "version", *aliases.values()]
    if adapter.level == "N2":
        names.append(TEXT_HASH_COLUMN)
    columns = sql.SQL(", ").join(sql.Identifier(n) for n in names)
    relation = sql.SQL(".").join(sql.Identifier(p) for p in adapter.view.split("."))
    return sql.SQL("SELECT {} FROM {}").format(columns, relation)


def _scalar(value: object) -> str | None:
    """A value from the database as a short string, or `None` (NULL, wrong type, over the cap)."""
    if isinstance(value, str) and len(value) <= MAX_VALUE_CHARS:
        return value
    return None


def _apply(mapping: C1Mapping, raw: object) -> str | None:
    """Final value of a mapping: the column value (or const) after the optional regex."""
    value = mapping.const if mapping.column is None else _scalar(raw)
    if value is None or mapping.pattern is None:
        return value
    try:
        match = mapping.pattern.search(value, timeout=_REGEX_TIMEOUT_S)
    except TimeoutError:
        return None
    return match.group(1) if match and match.groups() else None


def _fingerprint(version: str, c1: Mapping[str, str], text_hash: str | None) -> str:
    """Hash of (version + C1), and at N2 of (`text_hash` + version + C1)."""
    parts: list[object] = [version, sorted(c1.items())]
    if text_hash is not None:
        parts.insert(0, text_hash)
    payload = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def read_snapshot(conn: psycopg.Connection, adapter: Adapter) -> Snapshot:
    """Full snapshot of the adapter's view, in one read-only transaction after the catalog check."""
    aliases = view_columns(adapter)
    snap = Snapshot()
    with conn.transaction():
        check_adapter(_column_types(conn, adapter.view), adapter)
        with conn.cursor(name="ctxflow_observe") as cur:
            cur.itersize = _FETCH_SIZE
            cur.execute(_query(adapter, aliases))
            for row in cur:
                _add(snap, adapter, aliases, row)
    return snap


def _add(
    snap: Snapshot, adapter: Adapter, aliases: Mapping[str, str], row: tuple[object, ...]
) -> None:
    """Fold one view row into the snapshot (cap, regex, duplicates)."""
    chunk_id = _scalar(row[0])
    if chunk_id is None:
        snap.dropped_values += 1
        return
    version = _apply(adapter.version_from, row[1]) or ""
    n = len(aliases)
    raw = dict(zip(aliases, row[2 : 2 + n], strict=True))
    text_hash: str | None = None
    if adapter.level == "N2":
        candidate = row[2 + n]
        if isinstance(candidate, str) and _SHA256_HEX.fullmatch(candidate):
            text_hash = candidate
        else:
            snap.dropped_values += 1
    c1: dict[str, str] = {}
    for key, mapping in adapter.c1.items():
        value = _apply(mapping, raw.get(key))
        if value is not None:
            c1[key] = value
    snap.dropped_values += sum(1 for key in aliases if raw.get(key) is not None and key not in c1)
    new = IndexRow(version, c1, _fingerprint(version, c1, text_hash), text_hash)
    old = snap.rows.get(chunk_id)
    if old is not None:
        snap.duplicate_ids += 1
    if old is None or new.fingerprint < old.fingerprint:
        snap.rows[chunk_id] = new
