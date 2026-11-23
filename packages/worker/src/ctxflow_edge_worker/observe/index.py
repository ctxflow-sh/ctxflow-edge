"""Read the id, version and C1 keys of an index table through a read-only connection (level N1).

Adapters are untrusted input (they will arrive over the network), so before reading, the columns
an adapter names are checked against the database catalog, and every value read is a short scalar.
Chunk text and whole JSON columns cannot leave through a mapping.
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

__all__ = ["IndexRow", "Snapshot", "check_adapter", "connect_readonly", "read_snapshot"]

_FETCH_SIZE = 2000
_CONNECT_TIMEOUT_S = 10
_STATEMENT_TIMEOUT_MS = 60_000
_REGEX_TIMEOUT_S = 0.05
MAX_VALUE_CHARS: Final = 256
_TYPE_ARGS: Final = re.compile(r"\(.*\)")  # `character varying(255)` -> `character varying`
_JSON_TYPES: Final = frozenset({"json", "jsonb"})
_TEXT_TYPES: Final = frozenset({"text", "character varying", "character"})
_SCALAR_TYPES: Final = frozenset(
    {
        "integer",
        "smallint",
        "bigint",
        "numeric",
        "uuid",
        "boolean",
        "date",
        "timestamp without time zone",
        "timestamp with time zone",
    }
)


@dataclass(frozen=True, slots=True)
class IndexRow:
    """What the observer knows of one chunk. `fingerprint` is the unit of change detection."""

    version: str
    c1: Mapping[str, str]
    fingerprint: str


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
    """`schema.table` as a quoted identifier string that `to_regclass` resolves."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in name.split("."))


def _column_types(conn: psycopg.Connection, table: str) -> dict[str, str]:
    """`{column: data_type}` of the ONE relation the SELECT will read.

    The relation is resolved first with `to_regclass`, which follows the same `search_path` as the
    SELECT, and only its own columns are inspected: same-named tables in other schemas never mix.
    """
    found = conn.execute("SELECT to_regclass(%s)::oid", (_quoted(table),)).fetchone()
    oid = found[0] if found else None
    if oid is None:
        raise ConfigError(f"table {table!r} not found or not readable")
    rows = conn.execute(
        "SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute "
        "WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped",
        (oid,),
    ).fetchall()
    return {str(r[0]): _TYPE_ARGS.sub("", str(r[1])) for r in rows}


def check_adapter(types: Mapping[str, str], adapter: Adapter) -> None:
    """Reject an adapter whose mappings could carry content. Raises `ConfigError`.

    Rules: every column exists and is readable; none is the declared text column; a JSON column
    needs a `path`; only text and JSON columns take a `path`; no `vector`, `bytea` or other type.
    """
    refs: list[tuple[str, str, bool]] = [
        ("id_column", adapter.id_column, False),
        ("version_from", adapter.version_from.column or "", bool(adapter.version_from.path)),
    ]
    refs += [(k, m.column, bool(m.path)) for k, m in adapter.c1.items() if m.column is not None]
    for where, column, has_path in refs:
        kind = types.get(column)
        prefix = f"adapter {adapter.name}: {where}"
        if kind is None:
            raise ConfigError(f"{prefix}: column {column!r} not found or not readable")
        if column == adapter.text_column:
            raise ConfigError(f"{prefix}: the text column cannot be mapped")
        if kind in _JSON_TYPES and not has_path:
            raise ConfigError(f"{prefix}: JSON column {column!r} needs a path")
        if has_path and kind not in _JSON_TYPES | _TEXT_TYPES:
            raise ConfigError(f"{prefix}: a {kind} column takes no path")
        if kind not in _JSON_TYPES | _TEXT_TYPES | _SCALAR_TYPES:
            raise ConfigError(f"{prefix}: column type {kind} is not allowed")


def _expression(mapping: C1Mapping) -> sql.Composable:
    """SQL scalar of a column mapping. With a path only a string, number or boolean is returned."""
    assert mapping.column is not None
    column = sql.Identifier(mapping.column)
    if not mapping.path:
        return sql.SQL("{}::text").format(column)
    path = sql.Literal(list(mapping.path))
    return sql.SQL(
        "CASE WHEN jsonb_typeof({c}::jsonb #> {p}) IN ('string', 'number', 'boolean') "
        "THEN {c}::jsonb #>> {p} END"
    ).format(c=column, p=path)


def _query(adapter: Adapter, columns: Mapping[str, str]) -> sql.Composed:
    """`SELECT id, version, <one scalar per column mapping> FROM table`. Never text."""
    parts: list[sql.Composable] = [
        sql.SQL("{}::text").format(sql.Identifier(adapter.id_column)),
        _expression(adapter.version_from),
    ]
    parts += [_expression(adapter.c1[key]) for key in columns]
    return sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(parts), _relation(adapter.table))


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


def _fingerprint(version: str, c1: Mapping[str, str]) -> str:
    payload = json.dumps([version, sorted(c1.items())], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def read_snapshot(conn: psycopg.Connection, adapter: Adapter) -> Snapshot:
    """Full snapshot of the adapter table, in one read-only transaction after the catalog check."""
    columns = {key: f"c1_{i}" for i, (key, m) in enumerate(adapter.c1.items()) if m.column}
    snap = Snapshot()
    with conn.transaction():
        check_adapter(_column_types(conn, adapter.table), adapter)
        with conn.cursor(name="ctxflow_observe") as cur:
            cur.itersize = _FETCH_SIZE
            cur.execute(_query(adapter, columns))
            for row in cur:
                chunk_id = _scalar(row[0])
                if chunk_id is None:
                    snap.dropped_values += 1
                    continue
                version = _apply(adapter.version_from, row[1])
                c1: dict[str, str] = {}
                raw = dict(zip(columns, row[2:], strict=True))
                for key, mapping in adapter.c1.items():
                    value = _apply(mapping, raw.get(key))
                    if value is not None:
                        c1[key] = value
                snap.dropped_values += sum(
                    1
                    for key, mapping in adapter.c1.items()
                    if mapping.column is not None and raw.get(key) is not None and key not in c1
                )
                new = IndexRow(version or "", c1, _fingerprint(version or "", c1))
                old = snap.rows.get(chunk_id)
                if old is not None:
                    snap.duplicate_ids += 1
                if old is None or new.fingerprint < old.fingerprint:
                    snap.rows[chunk_id] = new
    return snap
