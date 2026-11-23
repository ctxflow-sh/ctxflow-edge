"""Declarative index adapters: load, validate against the semconv JSON Schema, never execute."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import regex
import yaml
from ctxflow_semconv import adapter_schema
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from ctxflow_edge_worker.config import ConfigError
from ctxflow_edge_worker.observe.jcs import canonical_json

__all__ = [
    "Adapter",
    "C1Mapping",
    "SourceAdapter",
    "load_adapters",
    "load_source_adapters",
    "parse_document",
]

_SCHEMA: Final[Draft202012Validator] = Draft202012Validator(
    json.loads(adapter_schema().read_text(encoding="utf-8"))
)
_DIGEST_LEN: Final = 16


@dataclass(frozen=True, slots=True)
class C1Mapping:
    """Where one C1 key comes from: a column (optionally a JSON path inside it) or a constant."""

    column: str | None
    path: tuple[str, ...]
    pattern: "regex.Pattern[str] | None"
    const: str | None


@dataclass(frozen=True, slots=True)
class Adapter:
    """One observed index: a customer-reviewed `view` over `table` (digest: `config_version`)."""

    name: str
    version: str
    connection: str
    level: Literal["N1", "N2"]
    table: str
    view: str
    id_column: str
    version_from: C1Mapping
    text_column: str | None
    c1: Mapping[str, C1Mapping]
    digest: str
    scope: str

    @property
    def config_version(self) -> str:
        """`<name>@<version>+<digest>`: the adapter that produced an event (reproducible, P6)."""
        return f"{self.name}@{self.version}+{self.digest}"


@dataclass(frozen=True, slots=True)
class SourceAdapter:
    """One observed source: documents of a directory or bucket (digest: `config_version`)."""

    name: str
    version: str
    connection: str
    backend: Literal["dir", "s3"]
    level: Literal["N1", "N2"]
    prefix: str
    include: tuple[str, ...]
    id_without_suffix: bool
    digest: str
    scope: str

    @property
    def config_version(self) -> str:
        """`<name>@<version>+<digest>`: the adapter that produced an event (reproducible, P6)."""
        return f"{self.name}@{self.version}+{self.digest}"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _mapping(key: str, raw: Mapping[str, object]) -> C1Mapping:
    column, const, pattern = raw.get("column"), raw.get("const"), raw.get("regex")
    path = raw.get("path", [])
    if not isinstance(path, list) or not all(isinstance(p, str) for p in path):
        raise ConfigError(f"c1 {key}: path must be a list of strings")
    try:
        compiled = regex.compile(pattern) if isinstance(pattern, str) else None
    except regex.error as exc:
        raise ConfigError(f"c1 {key}: invalid regex: {exc}") from None
    return C1Mapping(
        column=column if isinstance(column, str) else None,
        path=tuple(str(p) for p in path),
        pattern=compiled,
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
    # The fingerprint of a chunk depends on these fields only: another name or version
    # with the same layout keeps the state (see `state.py`).
    scope_fields = {
        k: doc.get(k)
        for k in ("level", "table", "view", "id_column", "version_from", "c1", "connection")
    }
    if level == "N2":  # the hash is part of the fingerprint only at N2; N1 scopes stay as they were
        scope_fields["text_column"] = doc.get("text_column")
    return Adapter(
        name=str(doc["name"]),
        version=str(doc["version"]),
        connection=str(doc["connection"]),
        level="N2" if level == "N2" else "N1",
        table=str(doc["table"]),
        view=str(doc["view"]),
        id_column=str(doc["id_column"]),
        version_from=_mapping("version_from", _dict(doc["version_from"])),
        text_column=str(doc["text_column"]) if "text_column" in doc else None,
        c1=c1,
        digest=_sha(canonical_json(doc))[:_DIGEST_LEN],
        scope=_sha(canonical_json(scope_fields)),
    )


def _build_source(doc: Mapping[str, object]) -> SourceAdapter:
    include = doc.get("include", ["*"])
    scope_fields = {
        k: doc.get(k)
        for k in ("level", "backend", "connection", "prefix", "include", "id_without_suffix")
    }
    return SourceAdapter(
        name=str(doc["name"]),
        version=str(doc["version"]),
        connection=str(doc["connection"]),
        backend="s3" if doc["backend"] == "s3" else "dir",
        level="N2" if doc["level"] == "N2" else "N1",
        prefix=str(doc.get("prefix", "")).strip("/"),
        include=tuple(str(g) for g in include) if isinstance(include, list) else ("*",),
        id_without_suffix=doc.get("id_without_suffix") is True,
        digest=_sha(canonical_json(doc))[:_DIGEST_LEN],
        scope=_sha(canonical_json(scope_fields)),
    )


def _validated(doc: object, label: str) -> dict[str, object]:
    """Check a parsed document against the schema. Raises `ConfigError` naming `label`."""
    try:
        canonical_json(doc)
    except ValueError as exc:
        raise ConfigError(f"{label}: {exc}") from None
    error = best_match(_SCHEMA.iter_errors(doc))
    if error is not None:
        where = ".".join(str(p) for p in error.absolute_path) or "<root>"
        raise ConfigError(f"{label}: {where}: {error.message[:200]}")
    return _dict(doc)


def parse_document(doc: object, label: str) -> Adapter | SourceAdapter:
    """Validate a parsed adapter document and build the adapter. Raises `ConfigError`.

    `name`, `kind` and `version` come from the document itself; `label` is only for messages.
    """
    checked = _validated(doc, label)
    if checked["kind"] == "source":
        return _build_source(checked)
    adapter = _build(checked)
    mapped = [adapter.id_column, adapter.version_from.column]
    mapped += [m.column for m in adapter.c1.values()]
    if adapter.text_column is not None and adapter.text_column in mapped:
        raise ConfigError(f"{label}: the text column cannot be mapped")
    return adapter


def load_adapter(path: Path) -> Adapter | SourceAdapter:
    """Parse and validate one adapter file. Raises `ConfigError` with the schema violation."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path.name}: cannot read adapter: {type(exc).__name__}") from None
    return parse_document(doc, path.name)


def _load_all(directory: Path) -> list[Adapter | SourceAdapter]:
    """Every `*.yaml` / `*.yml` file of a local directory (local mode, no signature)."""
    paths = sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")])
    return [load_adapter(p) for p in paths]


def _unique[T: (Adapter, SourceAdapter)](directory: Path, adapters: list[T]) -> list[T]:
    names = [a.name for a in adapters]
    if len(names) != len(set(names)):
        raise ConfigError(f"{directory}: two adapters have the same name")
    return adapters


def load_adapters(directory: Path) -> list[Adapter]:
    """The `kind: index` adapters of a directory (source adapters are skipped)."""
    return _unique(directory, [a for a in _load_all(directory) if isinstance(a, Adapter)])


def load_source_adapters(directory: Path) -> list[SourceAdapter]:
    """The `kind: source` adapters of a directory (index adapters are skipped)."""
    return _unique(directory, [a for a in _load_all(directory) if isinstance(a, SourceAdapter)])
