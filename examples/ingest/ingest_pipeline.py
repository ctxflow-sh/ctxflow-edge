"""The reference ingestion pipeline (parse -> chunk -> embed -> upsert) on the ctxflow extras.

There are no spans, no C1 metadata and no id code here: `ctxflow_otel.init()` (level 0) or
`ctxflow_transformations(...)` (level <= 2 lines) does all of it. What is left is the plain
LlamaIndex reference pipeline: incremental by document hash (docstore upserts), the same
chunking settings and a local vector store.
"""

import importlib
import io
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from ctxflow_otel.ingest.common import source_version
from ctxflow_otel.ingest.llamaindex import ctxflow_transformations, load_documents
from llama_index.core import Document
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.readers.base import BaseReader
from llama_index.core.schema import BaseNode, TransformComponent
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.core.vector_stores.simple import SimpleVectorStore
from pypdf import PdfReader

CHUNK_SIZE = 128  # tokens, as in the reference (the documents are short)
CHUNK_OVERLAP = 20
EMBED_DIM = 384  # the reference intfloat/multilingual-e5-small
DOCX_TEXT = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
DOCX_PARAGRAPH = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"


class PdfFileReader(BaseReader):
    """Text of a PDF with pypdf (LlamaIndex core ships no PDF reader)."""

    def load_data(self, file: Path, extra_info: dict[str, Any] | None = None) -> list[Document]:
        """One Document with the text of all pages."""
        text = "\n".join(page.extract_text() for page in PdfReader(str(file)).pages)
        return [Document(text=text, metadata=extra_info or {})]


class DocxFileReader(BaseReader):
    """Paragraph text of a .docx, read from its XML (no extra dependency)."""

    def load_data(self, file: Path, extra_info: dict[str, Any] | None = None) -> list[Document]:
        """One Document with one line per paragraph."""
        with zipfile.ZipFile(io.BytesIO(Path(file).read_bytes())) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
        lines = [
            "".join(t.text or "" for t in p.iter(DOCX_TEXT)) for p in root.iter(DOCX_PARAGRAPH)
        ]
        return [Document(text="\n".join(lines), metadata=extra_info or {})]


def read_documents(root: Path, parser: str) -> list[Document]:
    """Parse the files of a corpus version into Documents with their source id and hash.

    `lightweight`: LlamaIndex readers (md as text, pypdf, docx XML). `docling`: the Docling
    reader (optional extra; the ctxflow Docling hook adds the source id and the original hash).
    """
    if parser == "docling":
        return read_with_docling(root)
    return load_documents(root, file_extractor={".pdf": PdfFileReader(), ".docx": DocxFileReader()})


def read_with_docling(root: Path) -> list[Document]:
    """Docling -> Markdown -> Documents, with OCR and table models off (light and offline)."""
    docling_ok = importlib.util.find_spec("docling") and importlib.util.find_spec(
        "llama_index.readers.docling"
    )
    if not docling_ok:
        raise RuntimeError("Docling path needs: uv sync --all-packages --group docling")
    base: Any = importlib.import_module("docling.datamodel.base_models")
    options: Any = importlib.import_module("docling.datamodel.pipeline_options")
    converter_module: Any = importlib.import_module("docling.document_converter")
    reader_module: Any = importlib.import_module("llama_index.readers.docling")
    pdf_options = options.PdfPipelineOptions(do_ocr=False, do_table_structure=False)
    converter = converter_module.DocumentConverter(
        format_options={
            base.InputFormat.PDF: converter_module.PdfFormatOption(pipeline_options=pdf_options)
        }
    )
    reader = reader_module.DoclingReader(
        export_type=reader_module.DoclingReader.ExportType.MARKDOWN, doc_converter=converter
    )
    files = sorted(p for p in root.rglob("*") if p.suffix in {".md", ".pdf", ".docx"})
    documents: list[Document] = []
    for file in files:
        documents.extend(reader.load_data(file))
    return documents


class LocalIndex:
    """A docstore and a vector store persisted in `directory` (the reference pgvector, local)."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.docstore_path = directory / "docstore.json"
        self.vector_path = directory / "vector_store.json"
        directory.mkdir(parents=True, exist_ok=True)
        self.docstore = (
            SimpleDocumentStore.from_persist_path(str(self.docstore_path))
            if self.docstore_path.exists()
            else SimpleDocumentStore()
        )
        self.vector_store = (
            SimpleVectorStore.from_persist_path(str(self.vector_path))
            if self.vector_path.exists()
            else SimpleVectorStore()
        )

    def persist(self) -> None:
        """Write both stores to disk."""
        self.docstore.persist(str(self.docstore_path))
        self.vector_store.persist(str(self.vector_path))

    def forget_everything(self) -> None:
        """Drop all documents and chunks, so the next run rebuilds them (the reference `force`)."""
        for ref_doc_id in set(self.vector_store.data.text_id_to_ref_doc_id.values()):
            self.vector_store.delete(ref_doc_id)
        for doc_id in list(self.docstore.get_all_document_hashes().values()):
            self.docstore.delete_document(doc_id)


def ingest_version(
    index: LocalIndex,
    corpus: Path,
    version: str,
    *,
    level: int,
    deterministic: bool,
    parser: str = "lightweight",
    force: bool = False,
) -> list[BaseNode]:
    """Ingest one corpus version incrementally; return the chunks written by this run.

    Unchanged documents (same hash) are skipped, changed ones replace their chunks and
    documents absent from the version are deleted (docstore `UPSERTS_AND_DELETE`).
    `level` 0 relies on `init()` only; level 1 also adds the explicit `ctxflow_transformations`.
    """
    if force:
        index.forget_everything()
    transformations: list[TransformComponent] = [
        SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP),
        MockEmbedding(embed_dim=EMBED_DIM),
    ]
    if level >= 1:
        transformations = ctxflow_transformations(
            transformations, source_version=version, deterministic=deterministic
        )
    pipeline = IngestionPipeline(
        transformations=transformations,
        docstore=index.docstore,
        vector_store=index.vector_store,
        docstore_strategy=DocstoreStrategy.UPSERTS_AND_DELETE,
    )
    with source_version(version):
        nodes = list(pipeline.run(documents=read_documents(corpus / version, parser)))
    index.persist()
    return nodes
