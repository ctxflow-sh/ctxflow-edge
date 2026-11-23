"""Read the id, version and C1 keys of an index table through a read-only connection (level N1)."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from ctxflow_edge_worker.observe.adapter import Adapter, C1Mapping

__all__ = ["IndexRow", "connect_readonly", "read_snapshot"]

_FETCH_SIZE = 2000


@dataclass(frozen=True, slots=True)
class IndexRow:
    """What the observer knows of one chunk. `fingerprint` is the unit of change detection."""

    version: str
    c1: Mapping[str, str]
    fingerprint: str


def connect_readonly(dsn: str) -> psycopg.Connection:
    """Open a connection that cannot write and reports timestamps in UTC (stable versions)."""
    conn = psycopg.connect(dsn, options="-c timezone=UTC", autocommit=False)
    conn.read_only = True
    return conn


def _relation(name: str) -> sql.Composable:
    return sql.SQL(".").join(sql.Identifier(part) for part in name.split("."))


def _c1_expression(mapping: C1Mapping) -> sql.Composable:
    """Text expression of a column mapping; with a path, only the value at the path is read."""
    assert mapping.column is not None
    column = sql.Identifier(mapping.column)
    if not mapping.path:
        return sql.SQL("{}::text").format(column)
    return sql.SQL("({}::jsonb #>> {})").format(column, sql.Literal(list(mapping.path)))


def _query(adapter: Adapter, columns: Mapping[str, str]) -> sql.Composed:
    """`SELECT id, version, <one expression per column mapping> FROM table`. Never text."""
    parts: list[sql.Composable] = [
        sql.SQL("{}::text AS chunk_id").format(sql.Identifier(adapter.id_column)),
        sql.SQL("{} AS version").format(_c1_expression(adapter.version_from)),
    ]
    for key, alias in columns.items():
        parts.append(
            sql.SQL("{} AS {}").format(_c1_expression(adapter.c1[key]), sql.Identifier(alias))
        )
    return sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(parts), _relation(adapter.table))


def _c1_value(mapping: C1Mapping, raw: object) -> str | None:
    value = mapping.const if mapping.column is None else raw
    if not isinstance(value, str):
        return None
    if mapping.regex is not None:
        match = mapping.regex.search(value)
        return match.group(1) if match and match.groups() else None
    return value


def _fingerprint(version: str, c1: Mapping[str, str]) -> str:
    payload = json.dumps([version, sorted(c1.items())], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def read_snapshot(conn: psycopg.Connection, adapter: Adapter) -> dict[str, IndexRow]:
    """Full snapshot `{chunk_id: IndexRow}` of the adapter's table (one read-only transaction)."""
    columns = {key: f"c1_{i}" for i, (key, m) in enumerate(adapter.c1.items()) if m.column}
    snapshot: dict[str, IndexRow] = {}
    with conn.transaction(), conn.cursor(name="ctxflow_observe", row_factory=dict_row) as cur:
        cur.itersize = _FETCH_SIZE
        cur.execute(_query(adapter, columns))
        for row in cur:
            chunk_id = row["chunk_id"]
            if chunk_id is None:
                continue
            version = _c1_value(adapter.version_from, row["version"]) or ""
            c1: dict[str, str] = {}
            for key, mapping in adapter.c1.items():
                value = _c1_value(mapping, row.get(columns.get(key, "")))
                if value is not None:
                    c1[key] = value
            snapshot[str(chunk_id)] = IndexRow(version, c1, _fingerprint(version, c1))
    return snapshot
