"""A LlamaIndex ingestion that adds, changes and deletes documents, against a local vector store.

Run it with `ctxflow-instrument python ingest_app.py`. The ingestion has no manual spans: the
level-0 instrumentation of ctxflow reports the chunks, the upserts and the deletes. The source
ids carry the run id (`CTXFLOW_E2E_RUN`), so runs on one core do not share sources.
"""

import os
import tempfile
from pathlib import Path
from typing import Any

from ctxflow_otel.ingest.common import source_version
from ctxflow_otel.ingest.llamaindex import load_documents
from llama_index.core import Document
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.readers.base import BaseReader
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.core.vector_stores.simple import SimpleVectorStore

PAGE_BREAK = "\f"
HANDBOOK_V1 = (
    "Warranty. The Aurora kettle has a two year limited warranty. Keep the receipt."
    f"{PAGE_BREAK}"
    "Care. To descale the kettle boil water with white vinegar and rinse twice."
)
HANDBOOK_V2 = (
    "Warranty. The Aurora kettle has a two year limited warranty. Keep the receipt."
    f"{PAGE_BREAK}"
    "Care. Descale the kettle every month with citric acid and rinse three times."
)
FAQ = "Returns. Unused products can be returned within thirty days with the receipt."


class PagesReader(BaseReader):
    """A text file whose pages are separated by a form feed: one Document per page."""

    def load_data(self, file: Path, extra_info: dict[str, Any] | None = None) -> list[Document]:
        """One Document per page."""
        pages = Path(file).read_text().split(PAGE_BREAK)
        return [Document(text=page, metadata=extra_info or {}) for page in pages]


def ingest(
    root: Path,
    pipeline: IngestionPipeline,
    version: str,
) -> None:
    """Read the files under `root` as source version `version` and run them through `pipeline`."""
    with source_version(version):
        documents = load_documents(root, file_extractor={".pages": PagesReader()})
        pipeline.run(documents=documents)


def main(run: str) -> None:
    """Ingest two sources, re-ingest a changed page, then delete one document from the index."""
    vector_store = SimpleVectorStore()
    pipeline = IngestionPipeline(
        transformations=[
            SentenceSplitter(),
            MockEmbedding(embed_dim=8),
        ],
        docstore=SimpleDocumentStore(),
        vector_store=vector_store,
        docstore_strategy=DocstoreStrategy.UPSERTS,
    )
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / run).mkdir()  # the source ids are paths relative to the root: they start with it
        (root / run / "handbook.pages").write_text(HANDBOOK_V1)
        (root / run / "faq.md").write_text(FAQ)
        ingest(root, pipeline, "v1")
        (root / run / "handbook.pages").write_text(HANDBOOK_V2)
        ingest(root, pipeline, "v2")
        vector_store.delete(f"{run}/faq.md")
    live: dict[str, int] = {}
    for ref_doc_id in vector_store.data.text_id_to_ref_doc_id.values():
        live[ref_doc_id] = live.get(ref_doc_id, 0) + 1
    print(f"live chunks per document: {dict(sorted(live.items()))}")


if __name__ == "__main__":
    main(os.environ["CTXFLOW_E2E_RUN"])
