"""`unstructured-ingest` pipeline extra (part of `ctxflow-otel[unstructured]`).

Hooks the public pipeline classes (wrapt, installed when `unstructured_ingest` is imported):

- `Pipeline.run` -> `ingest.run` (root span of one run).
- `PipelineStep.run_async` (every sync `run` goes through it), the Unstructured step `partition`:
  labels the file with its C1 identity: `source_id`
  is the connector's `rel_path` (relative to the source root, extension kept; the bare file name if
  the connector gives none; never the absolute path) and `source_hash` the `source_hash` (plain
  sha256) of the downloaded file's bytes. The
  `partition()` call inside emits `ingest.parse` and writes the
  origin keys into the elements, which travel through the pipeline's ndjson files to the
  Unstructured chunk `PipelineStep`.
- `Chunker.run` -> `ingest.chunk` (see `ctxflow_otel.ingest.unstructured`). With deterministic ids
  on, the ids are redone after the library's own re-hash (`assign_and_map_hash_ids`) and the span
  carries the final ids.
- `Embedder.run` -> `ingest.embed` (with `ctxflow.chunks.ids`, the element ids in input order);
  records `ctxflow.embed_model` in each chunk's metadata.
- `PipelineStep.run_async` / `BatchPipelineStep.run_batch`, `identifier == "upload"` ->
  `ingest.upsert` (the whole destination write of one file; chunk ids read from the staged file
  when it is JSON or ndjson, nested or flattened by the destination's stager).
- `PipelineStep.process_multiprocess` (`num_processes > 1`): the steps run in a `multiprocessing`
  pool. `multiprocessing` as the pipeline module sees it is replaced by a proxy whose `Pool` starts
  the SDK in each worker before the library's own initializer (a `spawn`/`forkserver` worker starts
  from scratch; the library's tracer provider must not win). The library hands the trace context
  of the step to each task. `PipelineStep.run` (one task: a pool calls it through `_wrap_mp`, which
  cannot be wrapped because a pool pickles it) flushes the exporter of a forked worker when it
  ends, because a pool terminates its workers without a chance to flush.
- `PipelineStep.asyncio_run`: when the pipeline runs inside a running event loop the library hops
  to a worker thread; the wrapper copies the context there so identities and parent spans follow.

Not covered: the Unstructured API partition/chunk (`partition_by_api`, `chunk_by_api`: remote, no
local C1) and `ingest.delete` (the pipeline does not propagate deletions).
"""

import contextlib
import contextvars
import multiprocessing
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ctxflow_semconv import (
    CHUNKER_VERSION,
    EMBED_MODEL,
    ID_MODE,
    INGEST_EMBED_SPAN,
    INGEST_RUN_SPAN,
    INGEST_UPSERT_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_TITLE,
    SOURCE_VERSION,
    IdMode,
)
from opentelemetry.trace import Span, Status, StatusCode
from unstructured_ingest.data_types.file_data import FileData, file_data_from_file
from unstructured_ingest.utils.data_prep import get_json_data

from ctxflow_otel.ingest.common import (
    ChunkSource,
    chunk_text_hashes,
    declared_title,
    ingest_span,
    nonempty,
    set_chunks,
    sha256_file,
    source_hash,
    unversioned_label,
)
from ctxflow_otel.ingest.unstructured import (
    Identity,
    Stamped,
    chunk_scope,
    document_identity,
    finish_chunk_scope,
)
from ctxflow_otel.workers import ensure_worker_sdk, flush, parent_carrier

__all__ = ["make_pipeline_wrappers"]


def _start_worker(
    carrier: dict[str, str], initializer: Callable[..., object] | None, initargs: tuple[Any, ...]
) -> None:
    """Pool initializer: the SDK first, then the library's own initializer."""
    ensure_worker_sdk(carrier)
    if initializer is not None:
        initializer(*initargs)


class _WorkerPool:
    """`multiprocessing` for `PipelineStep.process_multiprocess`: its pools start the SDK."""

    def __getattr__(self, name: str) -> Any:
        return getattr(multiprocessing, name)

    def Pool(
        self,
        processes: int | None = None,
        initializer: Callable[..., object] | None = None,
        initargs: Sequence[Any] = (),
        **kwargs: Any,
    ) -> Any:
        """`multiprocessing.Pool` with `_start_worker` in front of `initializer`."""
        return multiprocessing.Pool(
            processes, _start_worker, (parent_carrier(), initializer, tuple(initargs)), **kwargs
        )


def install_worker_pool(module: Any) -> Callable[[], None]:
    """Make the pools of `unstructured_ingest.pipeline.interfaces` start the SDK in each worker.

    Returns the function that undoes it.
    """
    previous = module.mp
    if not isinstance(previous, _WorkerPool):
        module.mp = _WorkerPool()

    def undo() -> None:
        if isinstance(module.mp, _WorkerPool):
            module.mp = previous

    return undo


def _file_identity(path: str | None, file_data_path: str | None) -> Identity:
    """C1 identity of the downloaded file an Unstructured `PipelineStep` works on."""
    source_id: str | None = None
    if file_data_path:
        data: FileData = file_data_from_file(path=file_data_path)
        ids = data.source_identifiers
        if ids is not None:
            source_id = (ids.rel_path or ids.filename).replace("\\", "/").lstrip("/")
    source_hash: str | None = None
    if path:
        with contextlib.suppress(OSError):
            source_hash = sha256_file(path)
    return Identity(source_id, source_hash)


def _c1(item: Mapping[str, Any]) -> Mapping[str, Any]:
    """Where the C1 keys of a serialized element are: `metadata`, or top level if flattened."""
    meta = item.get("metadata")
    if isinstance(meta, Mapping) and SOURCE_ID in meta:
        return meta
    return item


def _stamped_from_dicts(items: Sequence[Mapping[str, Any]]) -> list[Stamped]:
    """One `Stamped` per source, read from the C1 keys and `element_id` of serialized elements.

    Works on elements as the Unstructured chunk and embed `PipelineStep`s write them and on the
    rows a destination's stager flattens them into (SQL, vector stores: C1 keys and `element_id`
    at the top level).
    """
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in items:
        if source_id := _c1(item).get(SOURCE_ID):
            groups[str(source_id)].append(item)
    out: list[Stamped] = []
    for source_id, rows in groups.items():
        meta = _c1(rows[0])
        stored = [r for r in rows if r.get("element_id")]
        digest = nonempty(meta.get(SOURCE_HASH)) or source_hash(
            "\n".join(str(r.get("text") or "") for r in rows)
        )
        version = nonempty(meta.get(SOURCE_VERSION)) or unversioned_label([digest])
        source = ChunkSource(
            source_id,
            version,
            digest,
            declared_title(*(_c1(r).get(SOURCE_TITLE) for r in rows)),
        )
        ids = [str(r["element_id"]) for r in stored]
        hashes = chunk_text_hashes(r.get("text") for r in stored)
        out.append(Stamped(source, meta.get(CHUNKER_VERSION, ""), ids, hashes))
    return out


def _staged_ids(path: str | Path | None) -> tuple[list[str], list[str], IdMode | None]:
    """Chunk ids and text hashes in a staged file, and the id mode stamped on them (None if not
    C1-stamped). Empty if the file is not JSON/ndjson.
    """
    if not path:
        return [], [], None
    try:
        rows = get_json_data(Path(path))
        stamped = _stamped_from_dicts(rows)
        mode = next((_c1(r).get(ID_MODE) for r in rows if _c1(r).get(SOURCE_ID)), None)
    except Exception:  # noqa: BLE001 - staged file in another format: no chunk ids
        return [], [], None
    ids = [i for s in stamped for i in s.ids]
    return ids, [h for s in stamped for h in s.hashes], IdMode(mode) if mode else None


def make_pipeline_wrappers(deterministic: bool) -> dict[str, Callable[..., Any]]:
    """The wrapt wrappers, keyed by their target (`Class.method`)."""
    mode = IdMode.DETERMINISTIC if deterministic else IdMode.DEFAULT

    def run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        with ingest_span(INGEST_RUN_SPAN, id_mode=mode):
            return wrapped(*args, **kwargs)

    def asyncio_run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        """Carry the context into the worker thread the library hops to inside a running loop."""
        context = contextvars.copy_context()
        args = list(args)
        fn = kwargs.pop("fn", None) or args.pop(0)

        async def inner(*a: Any, **k: Any) -> Any:
            for var, value in context.items():
                var.set(value)
            return await fn(*a, **k)

        return wrapped(inner, *args, **kwargs)

    async def step_run_async(
        wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any
    ) -> Any:
        step = getattr(instance, "identifier", "")
        if step == "partition":
            identity = _file_identity(kwargs.get("path"), kwargs.get("file_data_path"))
            with document_identity(identity):
                return await wrapped(*args, **kwargs)
        if step == "upload":
            file_data_path = kwargs.get("file_data_path")
            source = _file_identity(None, file_data_path).source_id
            attributes: dict[str, Any] = {SOURCE_ID: source} if source else {}
            ids, hashes, staged_mode = _staged_ids(kwargs.get("path"))
            with ingest_span(
                INGEST_UPSERT_SPAN, id_mode=staged_mode, attributes=attributes
            ) as span:
                if ids:
                    set_chunks(span, ids, hashes)
                result = await wrapped(*args, **kwargs)
                if _step_failed(instance, file_data_path):
                    _mark_failed(span)
                return result
        return await wrapped(*args, **kwargs)

    def run_batch(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        if getattr(instance, "identifier", "") != "upload":
            return wrapped(*args, **kwargs)
        contents = kwargs.get("contents") or (args[0] if args else [])
        staged = [_staged_ids(c.get("path")) for c in contents]
        modes = {m for _, _, m in staged if m is not None}
        with ingest_span(
            INGEST_UPSERT_SPAN, id_mode=modes.pop() if len(modes) == 1 else None
        ) as span:
            ids = [i for found, _, _ in staged for i in found]
            if ids:
                set_chunks(span, ids, [h for _, found, _ in staged for h in found])
            result = wrapped(*args, **kwargs)
            if _step_failed(instance, None):
                _mark_failed(span)
            return result

    def chunker_run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        with chunk_scope() as scope:
            items: list[dict[str, Any]] = wrapped(*args, **kwargs)
        if scope.groups:
            finish_chunk_scope(scope, [str(i["element_id"]) for i in items], _rename_dicts(items))
        return items

    def embedder_run(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        start = time.time_ns()
        items: list[dict[str, Any]] = wrapped(*args, **kwargs)
        model = _embed_model(instance.config)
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
                set_chunks(span, stamped.ids, stamped.hashes)
        return items

    def wrap_mp(wrapped: Callable[..., Any], instance: Any, args: Any, kwargs: Any) -> Any:
        try:
            return wrapped(*args, **kwargs)
        finally:
            flush()

    return {
        "install_worker_pool": install_worker_pool,
        "Pipeline.run": run,
        "PipelineStep.run": wrap_mp,
        "PipelineStep.asyncio_run": asyncio_run,
        "PipelineStep.run_async": step_run_async,
        "BatchPipelineStep.run_batch": run_batch,
        "Chunker.run": chunker_run,
        "Embedder.run": embedder_run,
    }


def _embed_model(config: Any) -> str:
    """The model the encoder really uses (its default if none is configured), else the provider."""
    with contextlib.suppress(Exception):
        encoder = config.get_embedder()
        if name := getattr(encoder.config, "embedder_model_name", None):
            return str(name)
    return str(config.embedding_model_name or config.embedding_provider or "unknown")


def _step_failed(instance: Any, file_data_path: str | None) -> bool:
    """True if Unstructured recorded a failure of this `PipelineStep` (`raise_on_error=False`)."""
    status = getattr(instance.context, "status", None) or {}
    entry = status.get(file_data_path) if file_data_path else None
    return (isinstance(entry, Mapping) and instance.identifier in entry) or (
        instance.identifier in status
    )


def _mark_failed(span: Span) -> None:
    """Error status on the span, without the message (it can hold content)."""
    span.set_status(Status(StatusCode.ERROR, "upload failed"))


def _rename_dicts(items: list[dict[str, Any]]) -> Callable[[Sequence[str]], None]:
    """Apply new ids to serialized elements (positional) and remap their `parent_id`."""

    def rename(new_ids: Sequence[str]) -> None:
        mapping = {str(i["element_id"]): new for i, new in zip(items, new_ids, strict=True)}
        for item, new_id in zip(items, new_ids, strict=True):
            item["element_id"] = new_id
            meta = item.get("metadata") or {}
            if meta.get("parent_id") in mapping:
                meta["parent_id"] = mapping[meta["parent_id"]]

    return rename
