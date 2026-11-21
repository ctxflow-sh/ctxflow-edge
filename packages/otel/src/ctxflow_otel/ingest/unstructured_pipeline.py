"""`unstructured-ingest` pipeline extra (part of `ctxflow-otel[unstructured]`).

Hooks the public pipeline classes (wrapt, installed when `unstructured_ingest` is imported):

- `Pipeline.run` -> `ingest.run` (root span of one run).
- `PipelineStep.run`, `identifier == "partition"`: labels the file with its C1 identity: `source_id`
  is the connector's `rel_path` (relative to the source root, extension kept; the bare file name if
  the connector gives none; never the absolute path) and `source_hash` the sha256 of the
  downloaded file's bytes. The `partition()` call inside emits `ingest.parse` and writes the
  origin keys into the elements, which travel through the pipeline's ndjson files to the chunk step.
- `Chunker.run` -> `ingest.chunk` (see `ctxflow_otel.ingest.unstructured`). With deterministic ids
  on, the ids are redone after the library's own re-hash (`assign_and_map_hash_ids`) and the span
  carries the final ids.
- `Embedder.run` -> `ingest.embed`; records `ctxflow.embed_model` in each chunk's metadata.
- `PipelineStep.run` / `BatchPipelineStep.run_batch`, `identifier == "upload"` -> `ingest.upsert`
  (the whole destination write of one file; chunk ids read from the staged file when it is JSON
  or ndjson).

Not covered: the Unstructured API partition/chunk (`partition_by_api`, `chunk_by_api`: remote, no
local C1) and `ingest.delete` (the pipeline does not propagate deletions). With
`num_processes > 1` the steps run in forked worker processes, whose spans are lost (the exporter
thread does not survive the fork): run with `num_processes=1` (`--num-processes 1`) to trace.
"""

import contextlib
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import (
    CHUNKER_VERSION,
    EMBED_MODEL,
    INGEST_CHUNK_SPAN,
    INGEST_EMBED_SPAN,
    INGEST_RUN_SPAN,
    INGEST_UPSERT_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_VERSION,
    IdMode,
)
from unstructured_ingest.data_types.file_data import FileData, file_data_from_file
from unstructured_ingest.utils.data_prep import get_json_data

from ctxflow_otel.ingest.common import (
    ChunkSource,
    chunk_id,
    ingest_span,
    set_chunks,
    sha256_hex,
)
from ctxflow_otel.ingest.unstructured import (
    Identity,
    Stamped,
    document_identity,
    pipeline_chunk_scope,
)

__all__ = ["PIPELINE_TARGETS", "make_pipeline_wrappers"]

PIPELINE_TARGETS: Final[dict[str, tuple[str, ...]]] = {
    "unstructured_ingest.pipeline.pipeline": ("Pipeline.run",),
    "unstructured_ingest.pipeline.interfaces": (
        "PipelineStep.run",
        "BatchPipelineStep.run_batch",
    ),
    "unstructured_ingest.processes.chunker": ("Chunker.run",),
    "unstructured_ingest.processes.embedder": ("Embedder.run",),
}


def _file_identity(path: str | None, file_data_path: str | None) -> Identity:
    """C1 identity of the downloaded file a step works on."""
    source_id: str | None = None
    if file_data_path:
        data: FileData = file_data_from_file(path=file_data_path)
        ids = data.source_identifiers
        if ids is not None:
            source_id = (ids.rel_path or ids.filename).replace("\\", "/").lstrip("/")
    source_hash: str | None = None
    if path:
        with contextlib.suppress(OSError):
            source_hash = sha256_hex(Path(path).read_bytes())
    return Identity(source_id, source_hash)


def _stamped_from_dicts(items: list[dict[str, Any]]) -> list[Stamped]:
    """One `Stamped` per source, read from the C1 keys of serialized elements."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        meta = item.get("metadata") or {}
        if meta.get(SOURCE_ID):
            groups[meta[SOURCE_ID]].append(item)
    out: list[Stamped] = []
    for source_id, rows in groups.items():
        meta = rows[0]["metadata"]
        source = ChunkSource(source_id, meta.get(SOURCE_VERSION, ""), meta.get(SOURCE_HASH, ""))
        out.append(
            Stamped(source, meta.get(CHUNKER_VERSION, ""), [str(r["element_id"]) for r in rows])
        )
    return out


def _rehash(items: list[dict[str, Any]]) -> None:
    """Replace the pipeline's element ids by C2 ids (in place) and remap `parent_id`."""
    renamed: dict[str, str] = {}
    position: dict[str, int] = defaultdict(int)
    for item in items:
        meta = item.get("metadata") or {}
        source_id = meta.get(SOURCE_ID)
        if not source_id:
            continue
        i = position[source_id]
        position[source_id] += 1
        new_id = chunk_id(
            source_id, meta[SOURCE_VERSION], meta[CHUNKER_VERSION], f"{source_id}:{i}"
        )
        renamed[item["element_id"]] = new_id
        item["element_id"] = new_id
    for item in items:
        meta = item.get("metadata") or {}
        if meta.get("parent_id") in renamed:
            meta["parent_id"] = renamed[meta["parent_id"]]


def make_pipeline_wrappers(deterministic: bool) -> dict[str, Callable[..., Any]]:
    """The wrapt wrappers, keyed by the target name in `PIPELINE_TARGETS`."""
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT

    def run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        with ingest_span(INGEST_RUN_SPAN, id_mode=mode):
            return wrapped(*args, **kwargs)

    def _upsert(
        wrapped: Callable[..., Any],
        path: str | None,
        file_data_path: str | None,
        args: Any,
        kw: Any,
    ) -> Any:
        identity = _file_identity(None, file_data_path)
        attributes: dict[str, Any] = {SOURCE_ID: identity.source_id} if identity.source_id else {}
        stamped: list[Stamped] = []
        if path:
            try:
                stamped = _stamped_from_dicts(get_json_data(Path(path)))
            except Exception:  # staged file in another format: no chunk ids  # noqa: BLE001
                stamped = []
        with ingest_span(INGEST_UPSERT_SPAN, id_mode=mode, attributes=attributes) as span:
            if stamped:
                set_chunks(span, [i for s in stamped for i in s.ids])
            return wrapped(*args, **kw)

    def step_run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        step = getattr(instance, "identifier", "")
        if step == "partition":
            identity = _file_identity(kwargs.get("path"), kwargs.get("file_data_path"))
            with document_identity(identity):
                return wrapped(*args, **kwargs)
        if step == "upload":
            return _upsert(wrapped, kwargs.get("path"), kwargs.get("file_data_path"), args, kwargs)
        return wrapped(*args, **kwargs)

    def run_batch(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        if getattr(instance, "identifier", "") != "upload":
            return wrapped(*args, **kwargs)
        contents = kwargs.get("contents") or (args[0] if args else [])
        with ingest_span(INGEST_UPSERT_SPAN, id_mode=mode) as span:
            ids: list[str] = []
            for content in contents:
                try:
                    ids.extend(
                        i
                        for s in _stamped_from_dicts(get_json_data(Path(content["path"])))
                        for i in s.ids
                    )
                except Exception:  # noqa: BLE001
                    continue
            if ids:
                set_chunks(span, ids)
            return wrapped(*args, **kwargs)

    def chunker_run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        start = time.time_ns()
        token = pipeline_chunk_scope().set(True)
        try:
            items: list[dict[str, Any]] = wrapped(*args, **kwargs)
        finally:
            pipeline_chunk_scope().reset(token)
        if deterministic:
            _rehash(items)
        _emit(items, start)
        return items

    def _emit(items: list[dict[str, Any]], start_ns: int) -> None:
        for stamped in _stamped_from_dicts(items):
            with ingest_span(
                INGEST_CHUNK_SPAN,
                stamped.source,
                chunker_version=stamped.chunker_version,
                id_mode=mode,
                start_time=start_ns,
            ) as span:
                set_chunks(span, stamped.ids)

    def embedder_run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        start = time.time_ns()
        items: list[dict[str, Any]] = wrapped(*args, **kwargs)
        config = instance.config
        model = str(config.embedding_model_name or config.embedding_provider or "unknown")
        for item in items:
            item.setdefault("metadata", {})[EMBED_MODEL] = model
        for stamped in _stamped_from_dicts(items):
            with ingest_span(
                INGEST_EMBED_SPAN,
                stamped.source,
                chunker_version=stamped.chunker_version,
                embed_model=model,
                id_mode=mode,
                start_time=start,
            ) as span:
                set_chunks(span, stamped.ids)
        return items

    return {
        "Pipeline.run": run,
        "PipelineStep.run": step_run,
        "BatchPipelineStep.run_batch": run_batch,
        "Chunker.run": chunker_run,
        "Embedder.run": embedder_run,
    }
