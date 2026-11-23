"""The view the customer reviews: what the observer is allowed to see of an index table.

`render_view` turns an adapter into SQL. The view exposes `id`, `version` and one text column per
mapped C1 key and nothing else; JSON paths are resolved here, in the customer's database, and only
a string, number or boolean comes out. The customer creates it and grants the observer's role
SELECT on the view only. The observer reads the view, never the base table. Level N2 will add a
`text_hash` column to this same generator.
"""

from ctxflow_edge_worker.observe.adapter import Adapter, C1Mapping

__all__ = ["render_view", "view_columns"]

_SCALARS = "('string', 'number', 'boolean')"


def view_columns(adapter: Adapter) -> dict[str, str]:
    """C1 key to the view column that carries it (`ctxflow.source_id` -> `source_id`).

    Only column mappings: a `const` is applied by the observer and needs no column.
    """
    return {
        key: key.removeprefix("ctxflow.").replace(".", "_")
        for key, mapping in adapter.c1.items()
        if mapping.column is not None
    }


def _ident(name: str) -> str:
    return ".".join('"' + part.replace('"', '""') + '"' for part in name.split("."))


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _expression(mapping: C1Mapping) -> str:
    """SQL text of one mapping. With a path only a scalar at the path is returned."""
    column = _ident(mapping.column or "")
    if not mapping.path:
        return f"{column}::text"
    path = "ARRAY[" + ", ".join(_literal(p) for p in mapping.path) + "]::text[]"
    return (
        f"CASE WHEN jsonb_typeof({column}::jsonb #> {path}) IN {_SCALARS} "
        f"THEN {column}::jsonb #>> {path} END"
    )


def render_view(adapter: Adapter) -> str:
    """`CREATE OR REPLACE VIEW` for the adapter, with the grant the customer has to run."""
    columns = [
        f"{_ident(adapter.id_column)}::text AS id",
        f"{_expression(adapter.version_from)} AS version",
        *(f"{_expression(adapter.c1[k])} AS {a}" for k, a in view_columns(adapter).items()),
    ]
    body = ",\n  ".join(columns)
    return (
        f"-- ctxflow observer view for adapter {adapter.config_version} ({adapter.level}).\n"
        "-- It exposes the chunk id, its version and the C1 keys; no chunk text.\n"
        "-- Review it, run it as the table owner, grant the observer role SELECT on it only.\n"
        f"CREATE OR REPLACE VIEW {_ident(adapter.view)} AS\nSELECT\n  {body}\n"
        f"FROM {_ident(adapter.table)};\n"
        f"-- GRANT SELECT ON {_ident(adapter.view)} TO <observer role>;\n"
    )
