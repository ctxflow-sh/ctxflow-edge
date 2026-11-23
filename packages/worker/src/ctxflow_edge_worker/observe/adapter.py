"""Declarative index adapters: load, validate against the semconv JSON Schema, never execute."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import yaml
from ctxflow_semconv import adapter_schema
from jsonschema import Draft202012Validator

from ctxflow_edge_worker.config import ConfigError

__all__ = ["Adapter", "C1Mapping", "load_adapters"]

_SCHEMA: Final[Draft202012Validator] = Draft202012Validator(
    json.loads(adapter_schema().read_text(encoding="utf-8"))
)
_DIGEST_LEN: Final = 16


@dataclass(frozen=True, slots=True)
class C1Mapping:
    """Where one C1 key comes from: a column (optionally a JSON path inside it) or a constant."""

    column: str | None
    path: tuple[str, ...]
    regex: re.Pattern[str] | None
    const: str | None


@dataclass(frozen=True, slots=True)
class Adapter:
    """One observed index table. `digest` identifies the file content (see `config_version`)."""

    name: str
    version: str
    connection: str
    level: Literal["N1", "N2"]
    table: str
    id_column: str
    version_from: C1Mapping
    c1: Mapping[str, C1Mapping]
    digest: str
    scope: str

    @property
    def config_version(self) -> str:
        """`<name>@<version>+<digest>`: the adapter that produced an event (reproducible, P6)."""
        return f"{self.name}@{self.version}+{self.digest}"


def _canonical(doc: object) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _mapping(key: str, raw: Mapping[str, object]) -> C1Mapping:
    column, const, pattern = raw.get("column"), raw.get("const"), raw.get("regex")
    path = raw.get("path", [])
    if not isinstance(path, list) or not all(isinstance(p, str) for p in path):
        raise ConfigError(f"c1 {key}: path must be a list of strings")
    try:
        regex = re.compile(pattern) if isinstance(pattern, str) else None
    except re.error as exc:
        raise ConfigError(f"c1 {key}: invalid regex: {exc}") from None
    return C1Mapping(
        column=column if isinstance(column, str) else None,
        path=tuple(str(p) for p in path),
        regex=regex,
        const=const if isinstance(const, str) else None,
    )


def _dict(value: object) -> dict[str, object]:
    """A schema-validated JSON object."""
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}


def _build(doc: Mapping[str, object]) -> Adapter:
    c1_raw = doc.get("c1", {})
    c1 = {
        key: _mapping(key, raw)
        for key, raw in (c1_raw.items() if isinstance(c1_raw, dict) else [])
        if isinstance(raw, dict)
    }
    level = doc["level"]
    # The fingerprint of a chunk depends on these fields only: another name, version or
    # connection with the same layout keeps the state (see `state.py`).
    scope_fields = {k: doc.get(k) for k in ("level", "table", "id_column", "version_from", "c1")}
    return Adapter(
        name=str(doc["name"]),
        version=str(doc["version"]),
        connection=str(doc["connection"]),
        level="N2" if level == "N2" else "N1",
        table=str(doc["table"]),
        id_column=str(doc["id_column"]),
        version_from=_mapping("version_from", _dict(doc["version_from"])),
        c1=c1,
        digest=_sha(_canonical(doc))[:_DIGEST_LEN],
        scope=_sha(_canonical(scope_fields)),
    )


def load_adapter(path: Path) -> Adapter:
    """Parse and validate one adapter file. Raises `ConfigError` with the schema violation."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path.name}: cannot read adapter: {type(exc).__name__}") from None
    errors = sorted(_SCHEMA.iter_errors(doc), key=lambda e: list(e.path))
    if errors:
        where = ".".join(str(p) for p in errors[0].path) or "<root>"
        raise ConfigError(f"{path.name}: {where}: {errors[0].message}")
    return _build(doc)


def load_adapters(directory: Path) -> list[Adapter]:
    """Load every `*.yaml` / `*.yml` file of a local directory (local mode, no signature)."""
    adapters = [
        load_adapter(p) for p in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")])
    ]
    names = [a.name for a in adapters]
    if len(names) != len(set(names)):
        raise ConfigError(f"{directory}: two adapters have the same name")
    return adapters
