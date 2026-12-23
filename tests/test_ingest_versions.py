"""The version of a document read (`ingest.parse`) equals the version of its chunks.

If they differed, the core would see the source "newer" than its chunks (false stale context).
One check per extra; Docling has no chunks of its own, so its label is checked against the
LlamaIndex chunk label for a document read through it. Also the source change time of a read.
"""

import hashlib
import inspect
import os
import re
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

_PREVIOUS = {k: os.environ.get(k) for k in ("OTEL_TRACES_EXPORTER", "CTXFLOW_DETERMINISTIC_IDS")}
os.environ["OTEL_TRACES_EXPORTER"] = "none"  # only while init() reads them: children inherit
os.environ["CTXFLOW_DETERMINISTIC_IDS"] = "on"

import ctxflow_otel  # noqa: E402
from ctxflow_otel import source_hash  # noqa: E402

PROVIDER = ctxflow_otel.init()  # before the libraries: the extras register when they are imported
for _name, _value in _PREVIOUS.items():
    if _value is None:
        del os.environ[_name]
    else:
        os.environ[_name] = _value
from ctxflow_otel.ingest.common import source_modified_at, source_version  # noqa: E402
from ctxflow_otel.ingest.docling import _Identity  # noqa: E402
from ctxflow_otel.ingest.llamaindex import load_documents  # noqa: E402
from ctxflow_otel.ingest.unstructured import wrap_parse  # noqa: E402
from ctxflow_semconv import (  # noqa: E402
    CHUNKER_VERSION,
    CHUNKS_IDS,
    INGEST_CHUNK_SPAN,
    INGEST_PARSE_SPAN,
    INGEST_RUN_SPAN,
    PIPELINE_ID,
    SOURCE_HASH,
    SOURCE_ID,
    SOURCE_MODIFIED_AT,
    SOURCE_TITLE,
    SOURCE_VERSION,
)
from llama_index.core import Document, VectorStoreIndex  # noqa: E402
from llama_index.core.embeddings import MockEmbedding  # noqa: E402
from llama_index.core.ingestion import IngestionPipeline  # noqa: E402
from llama_index.core.instrumentation import get_dispatcher  # type: ignore[attr-defined]  # noqa: E402
from llama_index.core.instrumentation.span import BaseSpan  # noqa: E402
from llama_index.core.instrumentation.span_handlers import BaseSpanHandler  # noqa: E402
from llama_index.core.node_parser import SentenceSplitter  # noqa: E402
from opentelemetry import context, trace  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter,
)
from pydantic import PrivateAttr  # noqa: E402
from unstructured.chunking.title import chunk_by_title  # noqa: E402
from unstructured.documents.elements import DataSourceMetadata, Element  # noqa: E402
from unstructured.partition.text import partition_text  # noqa: E402

TEXT = "# Refunds\n\nRefunds are accepted within 30 days.\n\nShipping takes five business days.\n"


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    """An in-memory exporter on the ctxflow provider."""
    monkeypatch.delenv("CTXFLOW_SOURCE_VERSION", raising=False)
    exporter = InMemorySpanExporter()
    PROVIDER.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter
    exporter.clear()


def _versions(exporter: InMemorySpanExporter, name: str) -> set[object]:
    found = [s for s in exporter.get_finished_spans() if s.name == name]
    assert found, f"no {name} span"
    return {(s.attributes or {}).get(SOURCE_VERSION) for s in found}


def _read_and_chunk_llamaindex(root: Path) -> list[str]:
    """Read and chunk the folder; the chunk ids."""
    documents = load_documents(root)
    pipeline = IngestionPipeline(transformations=[SentenceSplitter(chunk_size=64, chunk_overlap=8)])
    return [n.node_id for n in pipeline.run(documents=documents)]


@pytest.mark.parametrize("explicit", [None, "v7"])
def test_llamaindex_parse_and_chunks_share_the_version(
    spans: InMemorySpanExporter, tmp_path: Path, explicit: str | None
) -> None:
    """Unversioned (content label) and explicit (`source_version()`) documents agree."""
    (tmp_path / "a.md").write_text(TEXT)
    if explicit is None:
        _read_and_chunk_llamaindex(tmp_path)
    else:
        with source_version(explicit):
            _read_and_chunk_llamaindex(tmp_path)
    parse, chunk = _versions(spans, INGEST_PARSE_SPAN), _versions(spans, INGEST_CHUNK_SPAN)
    assert parse == chunk and len(parse) == 1
    assert next(iter(parse)) == (explicit or next(iter(chunk)))


@pytest.mark.parametrize("data_source", [None, "ds-7"])
def test_unstructured_parse_and_chunks_share_the_version(
    spans: InMemorySpanExporter, tmp_path: Path, data_source: str | None
) -> None:
    """The data-source version of the elements wins at parse time, as at chunk time."""
    path = tmp_path / "doc.txt"
    path.write_text(TEXT)

    def partition_from_source(filename: str) -> list[Element]:
        """What a connector's partition step returns: elements that carry their data source."""
        found = partition_text(filename=filename)
        for element in found:
            element.metadata.data_source = DataSourceMetadata(version=data_source)
        return found

    wrapper = wrap_parse if data_source else None
    if wrapper is None:
        elements = partition_text(filename=str(path))
    else:
        elements = wrapper(partition_from_source, None, (), {"filename": str(path)})
    chunk_by_title(elements, max_characters=60)
    parse, chunk = _versions(spans, INGEST_PARSE_SPAN), _versions(spans, INGEST_CHUNK_SPAN)
    assert parse == chunk and len(parse) == 1
    if data_source:
        assert parse == {data_source}


def test_docling_label_is_the_llamaindex_chunk_label(spans: InMemorySpanExporter) -> None:
    """A Docling-read single-page document without a version gets the label its chunks get."""
    digest = source_hash(TEXT)  # computed in this process, as Docling does
    document = Document(text=TEXT, metadata={SOURCE_ID: "kb/a.md", SOURCE_HASH: digest})
    IngestionPipeline(transformations=[SentenceSplitter(chunk_size=64, chunk_overlap=8)]).run(
        documents=[document]
    )
    read = _Identity("kb/a.md", digest, True, 0).attributes()
    assert _versions(spans, INGEST_CHUNK_SPAN) == {read[SOURCE_VERSION]}


def test_source_hash_is_the_plain_sha256_and_the_label_derives_from_it(
    spans: InMemorySpanExporter, tmp_path: Path
) -> None:
    """`source_hash` is the sha256 of the file bytes and the unversioned label is `h:<12 hex>`."""
    (tmp_path / "a.md").write_text(TEXT)
    _read_and_chunk_llamaindex(tmp_path)
    finished = [s for s in spans.get_finished_spans() if s.name.startswith("ingest.")]
    hashes = {(s.attributes or {}).get(SOURCE_HASH) for s in finished} - {None}
    versions = {(s.attributes or {}).get(SOURCE_VERSION) for s in finished} - {None}
    digest = hashlib.sha256((tmp_path / "a.md").read_bytes()).hexdigest()
    assert hashes == {digest}
    assert len(versions) == 1 and re.fullmatch(r"h:[0-9a-f]{12}", str(next(iter(versions))))


def _llamaindex_ids(text: str) -> list[str]:
    """Chunk ids of a document with a stable source id and a random document id."""
    document = Document(text=text, metadata={SOURCE_ID: "kb/a.md"})
    splitter = SentenceSplitter(chunk_size=64, chunk_overlap=8)
    return [
        n.node_id for n in IngestionPipeline(transformations=[splitter]).run(documents=[document])
    ]


def test_llamaindex_title_is_metadata_only(spans: InMemorySpanExporter) -> None:
    """The title is in the chunk metadata and the chunk span, and in no id or chunker version."""

    def run(metadata: dict[str, str]) -> list[Any]:
        document = Document(text=TEXT, metadata={SOURCE_ID: "kb/a.md", **metadata})
        splitter = SentenceSplitter(chunk_size=64, chunk_overlap=8)
        return list(IngestionPipeline(transformations=[splitter]).run(documents=[document]))

    plain, titled = run({}), run({SOURCE_TITLE: "Refund policy"})
    assert [n.node_id for n in titled] == [n.node_id for n in plain]
    assert all(SOURCE_TITLE not in n.metadata for n in plain)
    assert all(n.metadata[SOURCE_TITLE] == "Refund policy" for n in titled)
    assert all(SOURCE_TITLE in n.excluded_embed_metadata_keys for n in titled)
    assert all(SOURCE_TITLE in n.excluded_llm_metadata_keys for n in titled)
    assert [n.metadata[CHUNKER_VERSION] for n in titled] == [
        n.metadata[CHUNKER_VERSION] for n in plain
    ]
    last = [s for s in spans.get_finished_spans() if s.name == INGEST_CHUNK_SPAN][-1]
    assert (last.attributes or {}).get(SOURCE_TITLE) == "Refund policy"


def test_llamaindex_ids_are_stable_and_follow_the_content(spans: InMemorySpanExporter) -> None:
    """Same ids across runs; a random document id is made content-addressed by its sha256."""
    first, again = _llamaindex_ids(TEXT), _llamaindex_ids(TEXT)
    other = _llamaindex_ids(TEXT.replace("Refunds", "Returns"))
    assert first == again and len(first) == len(other)
    assert first != other


def test_unstructured_ids_without_a_filename(spans: InMemorySpanExporter) -> None:
    """The source id is `h:<hash>` of the texts: stable across runs, and the span has the ids."""

    def run() -> tuple[str, list[str], list[str]]:
        chunks = chunk_by_title(partition_text(text=TEXT), max_characters=60)
        span = [s for s in spans.get_finished_spans() if s.name == INGEST_CHUNK_SPAN][-1]
        raw = (span.attributes or {}).get(CHUNKS_IDS, ())
        assert isinstance(raw, Sequence) and not isinstance(raw, str)
        logged = [str(i) for i in raw]
        return str(getattr(chunks[0].metadata, SOURCE_ID)), [c.id for c in chunks], logged

    source, ids, logged = run()
    source2, ids2, _ = run()
    assert logged == ids  # the ids as the chunks have them
    assert source.startswith("h:") and (source, ids) == (source2, ids2)


def test_unstructured_ids_with_a_filename_follow_the_content(
    spans: InMemorySpanExporter, tmp_path: Path
) -> None:
    """Stable across runs; a changed text with the same shape gets other ids."""

    def ids(text: str) -> list[str]:
        path = tmp_path / "doc.txt"
        path.write_text(text)
        return [c.id for c in chunk_by_title(partition_text(filename=str(path)), max_characters=60)]

    first, again = ids(TEXT), ids(TEXT)
    other = ids(TEXT.replace("Refunds", "Returns"))
    assert first == again and len(first) == len(other)
    assert first != other


class _AttachingHandler(BaseSpanHandler[BaseSpan]):
    """What the OpenInference LlamaIndex handler does: make each span current, restore on exit."""

    _tokens: dict[str, Any] = PrivateAttr(default_factory=dict)

    @classmethod
    def class_name(cls) -> str:
        """Class name."""
        return "AttachingHandler"

    def new_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        parent_span_id: str | None = None,
        tags: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        """Start a span and make it the current one."""
        span = PROVIDER.get_tracer("oi").start_span(id_.split("-", 1)[0])
        self._tokens[id_] = (span, context.attach(trace.set_span_in_context(span)))
        return None

    def prepare_to_exit_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        result: Any | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        """Restore the context and end the span."""
        span, token = self._tokens.pop(id_, (None, None))
        if span is not None:
            context.detach(token)
            span.end()
        return None

    def prepare_to_drop_span(
        self,
        id_: str,
        bound_args: inspect.BoundArguments,
        instance: Any | None = None,
        err: BaseException | None = None,
        **kwargs: Any,
    ) -> BaseSpan | None:
        """Same as on exit."""
        return self.prepare_to_exit_span(id_, bound_args)


def test_our_spans_never_stay_the_current_span_next_to_another_handler(
    spans: InMemorySpanExporter,
) -> None:
    """A second handler that attaches and detaches in the same order leaves no span current."""
    handler = _AttachingHandler()
    get_dispatcher().add_span_handler(handler)
    try:
        document = Document(text=TEXT * 5, metadata={SOURCE_ID: "kb/a.md"})
        VectorStoreIndex.from_documents([document], embed_model=MockEmbedding(embed_dim=8))
        ingestion = IngestionPipeline(
            transformations=[SentenceSplitter(chunk_size=64, chunk_overlap=8)]
        )
        with ctxflow_otel.pipeline("run-1"):
            ingestion.run(documents=[document])
    finally:
        get_dispatcher().span_handlers.remove(handler)
    assert not trace.get_current_span().get_span_context().is_valid
    runs = [s for s in spans.get_finished_spans() if s.name == INGEST_RUN_SPAN]
    assert runs, "no ingest.run span"
    assert all((s.attributes or {}).get(PIPELINE_ID) == "run-1" for s in runs)


CHANGED_AT = "2026-01-02T03:04:05Z"
RFC3339_WITH_OFFSET = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)"


def _given_by_metadata(root: Path, changed_at: str) -> None:
    documents = load_documents(root, file_metadata=lambda _path: {SOURCE_MODIFIED_AT: changed_at})
    # README, "When the source changed": it goes on the read span, not on the documents.
    assert documents and all(SOURCE_MODIFIED_AT not in d.metadata for d in documents)


def _given_by_block(root: Path, changed_at: str) -> None:
    with source_modified_at(changed_at):
        load_documents(root)


@pytest.mark.parametrize("given", [_given_by_metadata, _given_by_block], ids=["metadata", "block"])
@pytest.mark.parametrize("changed_at", [CHANGED_AT, "2026-01-02T05:04:05+02:00"], ids=["utc", "+2"])
def test_llamaindex_parse_has_the_source_change_time_the_app_gives(
    spans: InMemorySpanExporter,
    tmp_path: Path,
    given: Callable[[Path, str], None],
    changed_at: str,
) -> None:
    """`ctxflow.source_modified_at` on `ingest.parse`: that instant, RFC 3339 with offset."""
    (tmp_path / "a.md").write_text(TEXT)
    given(tmp_path, changed_at)
    (value,) = (
        (s.attributes or {}).get(SOURCE_MODIFIED_AT)
        for s in spans.get_finished_spans()
        if s.name == INGEST_PARSE_SPAN
    )
    assert isinstance(value, str) and re.fullmatch(RFC3339_WITH_OFFSET, value), value
    read = datetime.fromisoformat(value)
    assert read == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    if changed_at == CHANGED_AT:
        assert read.utcoffset() == timedelta(0)


def test_llamaindex_parse_never_takes_the_change_time_from_the_disk(
    spans: InMemorySpanExporter, tmp_path: Path
) -> None:
    """Nothing given: no attribute, although the file has a modification time."""
    path = tmp_path / "a.md"
    path.write_text(TEXT)
    os.utime(path, (1_600_000_000, 1_600_000_000))
    load_documents(tmp_path)
    (parse,) = (s for s in spans.get_finished_spans() if s.name == INGEST_PARSE_SPAN)
    assert SOURCE_MODIFIED_AT not in (parse.attributes or {})
