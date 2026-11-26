"""The version of a document read (`ingest.parse`) equals the version of its chunks.

If they differed, the core would see the source "newer" than its chunks (false stale context).
One check per extra; Docling has no chunks of its own, so its label is checked against the
LlamaIndex chunk label for a document read through it.
"""

import hashlib
import inspect
import json
import os
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

_PREVIOUS = {
    k: os.environ.get(k)
    for k in ("OTEL_TRACES_EXPORTER", "CTXFLOW_DETERMINISTIC_IDS", "CTXFLOW_CUSTODY")
}
os.environ["OTEL_TRACES_EXPORTER"] = "none"  # only while init() reads them: children inherit
os.environ["CTXFLOW_DETERMINISTIC_IDS"] = "on"
os.environ["CTXFLOW_CUSTODY"] = "on"  # these checks are about the keyed ids and hashes of custody

import ctxflow_otel  # noqa: E402
from ctxflow_otel import CustodySpanExporter, source_hash  # noqa: E402
from ctxflow_otel.ingest.common import chunk_text_hashes, set_chunks  # noqa: E402
from ctxflow_otel.text import id_hash  # noqa: E402

PROVIDER = ctxflow_otel.init()  # before the libraries: the extras register when they are imported
for _name, _value in _PREVIOUS.items():
    if _value is None:
        del os.environ[_name]
    else:
        os.environ[_name] = _value
from ctxflow_otel.ingest.common import source_version  # noqa: E402
from ctxflow_otel.ingest.docling import _Identity  # noqa: E402
from ctxflow_otel.ingest.llamaindex import load_documents  # noqa: E402
from ctxflow_otel.ingest.unstructured import wrap_parse  # noqa: E402
from ctxflow_semconv import (  # noqa: E402
    CHUNKS_IDS,
    INGEST_CHUNK_SPAN,
    INGEST_PARSE_SPAN,
    SOURCE_HASH,
    SOURCE_ID,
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


@pytest.fixture(params=[None, "customer-key"], ids=["no-key", "key"])
def spans(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[InMemorySpanExporter]:
    """An in-memory exporter on the ctxflow provider, with and without the customer key."""
    monkeypatch.delenv("CTXFLOW_SOURCE_VERSION", raising=False)
    if request.param is None:
        monkeypatch.delenv("CTXFLOW_HMAC_KEY", raising=False)
    else:
        monkeypatch.setenv("CTXFLOW_HMAC_KEY", request.param)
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
    digest = source_hash(TEXT) or ""  # computed in this process, as Docling does
    metadata = {SOURCE_ID: "kb/a.md", **({SOURCE_HASH: digest} if digest else {})}
    document = Document(text=TEXT, metadata=metadata)
    IngestionPipeline(transformations=[SentenceSplitter(chunk_size=64, chunk_overlap=8)]).run(
        documents=[document]
    )
    read = _Identity("kb/a.md", digest, True, 0).attributes()
    assert _versions(spans, INGEST_CHUNK_SPAN) == {read[SOURCE_VERSION]}


def test_source_hash_is_keyed_and_the_unversioned_label_reveals_nothing(
    spans: InMemorySpanExporter, tmp_path: Path
) -> None:
    """With a key `source_hash` is the file HMAC and the label is keyed; without a key, neither."""
    (tmp_path / "a.md").write_text(TEXT)
    _read_and_chunk_llamaindex(tmp_path)
    finished = [s for s in spans.get_finished_spans() if s.name.startswith("ingest.")]
    hashes = {(s.attributes or {}).get(SOURCE_HASH) for s in finished} - {None}
    versions = {(s.attributes or {}).get(SOURCE_VERSION) for s in finished} - {None}
    if os.environ.get("CTXFLOW_HMAC_KEY"):
        assert hashes == {source_hash((tmp_path / "a.md").read_bytes())}
        assert all(str(v).startswith("k:") for v in versions)  # keyed label (ADR-014)
        assert hashes != {hashlib.sha256((tmp_path / "a.md").read_bytes()).hexdigest()}
    else:
        assert hashes == set()
        assert versions == {"unversioned"}


def _llamaindex_ids(text: str) -> list[str]:
    """Chunk ids of a document with a stable source id and a random document id."""
    document = Document(text=text, metadata={SOURCE_ID: "kb/a.md"})
    splitter = SentenceSplitter(chunk_size=64, chunk_overlap=8)
    return [
        n.node_id for n in IngestionPipeline(transformations=[splitter]).run(documents=[document])
    ]


def test_llamaindex_ids_are_stable_and_never_a_content_digest(spans: InMemorySpanExporter) -> None:
    """Same ids across runs; they depend on the text only through the keyed hash."""
    first, again = _llamaindex_ids(TEXT), _llamaindex_ids(TEXT)
    other = _llamaindex_ids(TEXT.replace("Refunds", "Returns"))
    assert first == again and len(first) == len(other)
    if os.environ.get("CTXFLOW_HMAC_KEY"):
        assert first != other  # content-addressed, but only by the keyed hash
    else:
        assert first == other  # content-free: the position decides


def test_unstructured_ids_without_a_filename(spans: InMemorySpanExporter) -> None:
    """The source id and ids: keyed and stable with a key, random per document without one."""

    def run() -> tuple[str, list[str], list[str]]:
        chunks = chunk_by_title(partition_text(text=TEXT), max_characters=60)
        span = [s for s in spans.get_finished_spans() if s.name == INGEST_CHUNK_SPAN][-1]
        raw = (span.attributes or {}).get(CHUNKS_IDS, ())
        assert isinstance(raw, Sequence) and not isinstance(raw, str)
        logged = [str(i) for i in raw]
        return str(getattr(chunks[0].metadata, SOURCE_ID)), [c.id for c in chunks], logged

    source, ids, logged = run()
    source2, ids2, _ = run()
    key = os.environ.get("CTXFLOW_HMAC_KEY")
    # The span carries the pseudonyms of the ids the chunks have; none without a key.
    assert logged == ([id_hash(i, key.encode()) for i in ids] if key else [])
    if key:
        assert source.startswith("k:") and (source, ids) == (source2, ids2)  # keyed label
    else:
        assert source.startswith("u:") and source != source2 and ids != ids2


def test_unstructured_ids_with_a_filename_never_follow_the_content_without_a_key(
    spans: InMemorySpanExporter, tmp_path: Path
) -> None:
    """Stable across runs; without a key a changed text with the same shape keeps the ids."""

    def ids(text: str) -> list[str]:
        path = tmp_path / "doc.txt"
        path.write_text(text)
        return [c.id for c in chunk_by_title(partition_text(filename=str(path)), max_characters=60)]

    first, again = ids(TEXT), ids(TEXT)
    other = ids(TEXT.replace("Refunds", "Returns"))
    assert first == again and len(first) == len(other)
    if os.environ.get("CTXFLOW_HMAC_KEY"):
        assert first != other
    else:
        assert first == other


def test_no_raw_chunk_id_in_any_exported_attribute(
    spans: InMemorySpanExporter, tmp_path: Path
) -> None:
    """After the custody, no attribute holds a chunk id as the store holds it (key or no key)."""
    key = os.environ.get("CTXFLOW_HMAC_KEY")
    exported = InMemorySpanExporter()
    custody = CustodySpanExporter(exported, key.encode() if key else None)
    library_id = "9f86d081884c7d659a2feaa0c55ad015"  # sha256(filename+text+page+seq)[:32]
    (tmp_path / "a.md").write_text(TEXT)
    node_ids = _read_and_chunk_llamaindex(tmp_path)
    chunks = chunk_by_title(partition_text(filename=str(tmp_path / "a.md")), max_characters=60)
    raw = {library_id, *node_ids, *(c.id for c in chunks)}
    tracer = PROVIDER.get_tracer("sweep")
    for kind, prefix in (
        ("retrieval", "retrieval.documents"),
        ("rerank", "reranker.output_documents"),
    ):
        with tracer.start_as_current_span(kind) as span:
            for i, item in enumerate(sorted(raw)):
                span.set_attribute(f"{prefix}.{i}.document.id", item)
                span.set_attribute(f"{prefix}.{i}.document.content", "some text")
    with tracer.start_as_current_span("ingest.upsert") as span:
        set_chunks(span, sorted(raw), chunk_text_hashes(["t"] * len(raw)))
    custody.export([s for s in spans.get_finished_spans()])
    flat = json.dumps(
        [dict(s.attributes or {}) for s in exported.get_finished_spans()], default=str
    )
    assert len(raw) > 3
    assert not [i for i in raw if i in flat]
    pseudonym = id_hash(library_id, key.encode() if key else None)
    if key:
        assert pseudonym is not None and pseudonym in flat
    else:
        assert CHUNKS_IDS not in flat and ".document.id" not in flat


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
        pipeline = IngestionPipeline(
            transformations=[SentenceSplitter(chunk_size=64, chunk_overlap=8)]
        )
        pipeline.run(documents=[document])
    finally:
        get_dispatcher().span_handlers.remove(handler)
    assert not trace.get_current_span().get_span_context().is_valid
