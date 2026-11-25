"""Write-side and read-side chunk identity for the same chunks.

Ingests the sample corpus with the LlamaIndex extra (`init()` only), then runs a retrieval over
the first chunks it wrote. The `ingest.*` spans carry `ctxflow.chunks.ids` and
`ctxflow.chunks.text_hashes`; the retrieval span gets `ctxflow.retrieval.item_ids` and
`item_hashes` from the SDK. For the same chunk the two hashes are equal. Run from the repo root:
`uv run python examples/usage/ingest_and_read.py` (telemetry goes where `OTEL_*` says).
"""

import importlib
import os
import sys
import tempfile
from pathlib import Path

import ctxflow_otel
import ctxflow_semconv as sc
from llama_index.core.schema import MetadataMode
from opentelemetry import trace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ingest"))
tracer = trace.get_tracer("ctxflow.example.usage.read")


def main() -> None:
    """Ingest corpus v1 (version `v1`), then read back the first three chunks."""
    os.environ.setdefault("CTXFLOW_DETERMINISTIC_IDS", "on")
    provider = ctxflow_otel.init()
    pipeline = importlib.import_module("ingest_pipeline")  # after init(), as run_llamaindex.py

    with tempfile.TemporaryDirectory(prefix="ctxflow-usage-ingest-") as work:
        index = pipeline.LocalIndex(Path(work))
        nodes = pipeline.ingest_version(
            index, HERE.parent / "ingest" / "corpus", "v1", level=0, deterministic=True
        )
    identity = ctxflow_otel.conversation("conv-ingest-read", user_id="user-7", turn=0)
    with identity, tracer.start_as_current_span(sc.AGENT_TURN_SPAN) as turn:
        turn.set_attribute("openinference.span.kind", "AGENT")
        with tracer.start_as_current_span(sc.RETRIEVAL_SPAN) as span:
            span.set_attribute("openinference.span.kind", "RETRIEVER")
            for i, node in enumerate(nodes[:3]):
                span.set_attribute(sc.RETRIEVAL_DOC_ID_FMT.format(i=i), node.node_id)
                text = node.get_content(metadata_mode=MetadataMode.NONE)
                span.set_attribute(f"retrieval.documents.{i}.document.content", text)
    print(f"{len(nodes)} chunks written, 3 read")
    provider.shutdown()


if __name__ == "__main__":
    main()
