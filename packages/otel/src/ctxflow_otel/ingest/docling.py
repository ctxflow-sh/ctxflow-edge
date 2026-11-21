"""Docling ingestion extra (`ctxflow-otel[docling]`, docling 2.x).

Two public entry points are wrapped (wrapt, post-import hooks, so nothing loads Docling in an app
that never converts):

- `DocumentConverter.convert_all` (`convert` calls it, so one hook covers both). Every converted
  document gets an `ingest.parse` span: `ctxflow.source_id` (path relative to
  `CTXFLOW_SOURCE_ROOT`, extension kept; the bare file name if the file is outside the root),
  `ctxflow.source_hash` (sha256 of the ORIGINAL file bytes, not of the converted text) and
  `ctxflow.parse.chars` (length of the Markdown export; size only, never the text). A failed
  conversion marks the span as an error. Sources that are not a local file or a `DocumentStream`
  over bytes (URLs) get the span without identity.
- `DoclingReader.lazy_load_data` of `llama-index-readers-docling`, if installed. Each Document
  gets `ctxflow.source_id` and `ctxflow.source_hash` in its metadata (hidden from embeddings and
  LLMs; metadata the caller passed in `extra_info` wins) and, if its id is a random uuid4, the
  source id as its id. The LlamaIndex extra then takes C1 from the Document, so the chunks of
  `DoclingNodeParser` carry the hash of the original file, not of the JSON the reader produced,
  and have stable ids for deterministic mode.

`DoclingNodeParser` chunks are stamped by the LlamaIndex extra; its chunker version is
`llamaindex-docling-<chunker kind>-<hash>` (the hash covers the chunker's fields: `max_tokens`,
tokenizer model, `merge_peers`...). Not covered: Docling used without LlamaIndex (no chunk
stamping; use `source_metadata()` to get C1 for your own chunks), `convert_string`, and ZIP
archives (the results are not paired with a source).
"""

import logging
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, Final

from ctxflow_semconv import INGEST_PARSE_SPAN, SOURCE_HASH, SOURCE_ID
from opentelemetry.instrumentation.utils import unwrap
from opentelemetry.trace import Span, Status, StatusCode
from wrapt import wrap_function_wrapper

from ctxflow_otel.ingest.common import (
    ingest_span,
    is_random_id,
    relative_source,
    set_parse_chars,
    sha256_file,
    sha256_hex,
)

__all__ = ["install_converter", "install_reader", "source_metadata", "uninstall"]

_log = logging.getLogger(__name__)
_CONVERTER: Final = "docling.document_converter"
_READER: Final = "llama_index.readers.docling.base"


def _identity(source: object) -> dict[str, str] | None:
    """C1 (`source_id`, `source_hash`) of the original: a local file or an in-memory stream."""
    if isinstance(source, str | Path):
        path = Path(source)
        if not path.is_file():
            return None  # a URL (or a path that does not exist: Docling will raise)
        return {
            SOURCE_ID: relative_source(path.absolute()) or path.name,
            SOURCE_HASH: sha256_file(path),
        }
    name = getattr(source, "name", None)
    buffer = getattr(getattr(source, "stream", None), "getbuffer", None)  # BytesIO
    if isinstance(name, str) and callable(buffer):
        return {SOURCE_ID: name, SOURCE_HASH: sha256_hex(bytes(buffer()))}
    return None


def source_metadata(source: str | Path) -> dict[str, str]:
    """C1 metadata (`ctxflow.source_id`, `ctxflow.source_hash`) of a local file, else `{}`.

    For code that chunks Docling output itself: put it in the metadata of your chunks.
    """
    return _identity(source) or {}


def _annotate(span: Span, result: Any, identity: dict[str, str] | None, name: str) -> None:
    """Identity, error status and parse length of one `ConversionResult` on its span."""
    if identity and name == getattr(result.input.file, "name", None):  # paired with its source
        span.set_attributes(identity)
    status = str(getattr(result.status, "value", result.status))
    if status == "failure":
        span.set_status(Status(StatusCode.ERROR, "Docling conversion failed"))
        return
    try:
        set_parse_chars(span, len(result.document.export_to_markdown()))
    except Exception:  # boundary: tracing must never break the conversion
        _log.debug("ingest.parse: could not measure the parsed text", exc_info=True)


def _file_name(source: object) -> str | None:
    if isinstance(source, str | Path):
        return Path(source).name
    name = getattr(source, "name", None)
    return name if isinstance(name, str) else None


def _traced(results: Iterator[Any], sources: list[Any]) -> Iterator[Any]:
    """Yield the conversion results, one `ingest.parse` span per document (its conversion time)."""
    for source in sources:
        start = time.time_ns()
        identity = _identity(source)
        try:
            result = next(results)
        except StopIteration:
            return
        except BaseException as exc:
            with ingest_span(
                INGEST_PARSE_SPAN, attributes=dict(identity or {}), start_time=start
            ) as s:
                s.record_exception(exc)
                s.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        with ingest_span(INGEST_PARSE_SPAN, start_time=start) as span:
            _annotate(span, result, identity, _file_name(source) or "")
        yield result
    yield from results  # more results than sources (archives): no identity


def _convert_all(
    wrapped: Callable[..., Iterator[Any]], _instance: object, args: Any, kwargs: Any
) -> Any:
    """Wrapper of `DocumentConverter.convert_all`: materializes the sources, traces the results."""
    sources = list(args[0] if args else kwargs["source"])
    if args:
        args = (sources, *args[1:])
    else:
        kwargs["source"] = sources
    return _traced(wrapped(*args, **kwargs), sources)


def _reader_sources(file_path: Any) -> list[Any]:
    if isinstance(file_path, Iterable) and not isinstance(file_path, str):
        return list(file_path)
    return [file_path]


def _lazy_load_data(
    wrapped: Callable[..., Iterator[Any]], _instance: object, args: Any, kwargs: Any
) -> Any:
    """Wrapper of `DoclingReader.lazy_load_data`: C1 of the original file on each Document."""
    sources = _reader_sources(args[0] if args else kwargs["file_path"])
    if args:
        args = (sources, *args[1:])
    else:
        kwargs["file_path"] = sources
    return _stamped(wrapped(*args, **kwargs), sources)


def _stamped(documents: Iterator[Any], sources: list[Any]) -> Iterator[Any]:
    for source, document in zip(sources, documents, strict=False):
        meta = _identity(source)
        if meta:
            document.metadata = {**meta, **document.metadata}
            document.excluded_embed_metadata_keys = [*document.excluded_embed_metadata_keys, *meta]
            document.excluded_llm_metadata_keys = [*document.excluded_llm_metadata_keys, *meta]
            if is_random_id(document.id_):
                document.id_ = document.metadata[SOURCE_ID]
        yield document


def install_converter() -> None:
    """Wrap `DocumentConverter.convert_all` (call once Docling is imported)."""
    wrap_function_wrapper(_CONVERTER, "DocumentConverter.convert_all", _convert_all)


def install_reader() -> None:
    """Wrap `DoclingReader.lazy_load_data` (call once `llama-index-readers-docling` is imported)."""
    wrap_function_wrapper(_READER, "DoclingReader.lazy_load_data", _lazy_load_data)


def uninstall() -> None:
    """Remove the wrappers that are installed."""
    if (converter := sys.modules.get(_CONVERTER)) is not None:
        unwrap(converter.DocumentConverter, "convert_all")
    if (reader := sys.modules.get(_READER)) is not None:
        unwrap(reader.DoclingReader, "lazy_load_data")
