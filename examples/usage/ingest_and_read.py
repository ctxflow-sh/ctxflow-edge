"""Write-side and read-side chunk identity for the same chunks, in two processes.

`ingest` ingests the sample corpus with the LlamaIndex extra (`init()` only) and saves the chunks
as stored (id and text) in `--index`; `read` loads them and runs a retrieval over the first three.
The `ingest.*` spans carry `ctxflow.chunks.ids` and `ctxflow.chunks.text_hashes`; the retrieval
span gets `ctxflow.retrieval.item_ids` and `item_hashes` from the SDK. With `CTXFLOW_HMAC_KEY`
the hashes are HMACs: set the SAME key (and the same `CTXFLOW_CUSTODY`) in both processes and the
two hashes of a chunk are equal. Without a key they are plain sha256 with the default
`CTXFLOW_CUSTODY=off`, and there are none with custody. Run from the repo root:
`uv run python examples/usage/ingest_and_read.py ingest --index /tmp/idx`, then `... read ...`.
"""

import argparse
import importlib
import json
import os
import sys
from pathlib import Path

import ctxflow_otel
import ctxflow_semconv as sc
from llama_index.core.schema import MetadataMode
from opentelemetry import trace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ingest"))
tracer = trace.get_tracer("ctxflow.example.usage.read")


def ingest(index: Path) -> int:
    """Ingest corpus v1 (version `v1`) and save the chunks as the vector store holds them."""
    pipeline = importlib.import_module("ingest_pipeline")  # after init(), as run_llamaindex.py
    store = pipeline.LocalIndex(index)
    nodes = pipeline.ingest_version(
        store, HERE.parent / "ingest" / "corpus", "v1", level=0, deterministic=True
    )
    stored = [
        {"id": n.node_id, "text": n.get_content(metadata_mode=MetadataMode.NONE)} for n in nodes
    ]
    (index / "chunks.json").write_text(json.dumps(stored))
    return len(stored)


def read(index: Path) -> None:
    """Run a retrieval over the first three stored chunks, as a vector store would return them."""
    chunks = json.loads((index / "chunks.json").read_text())[:3]
    identity = ctxflow_otel.conversation("conv-ingest-read", user_id="user-7", turn=0)
    with identity, tracer.start_as_current_span(sc.AGENT_TURN_SPAN) as turn:
        turn.set_attribute("openinference.span.kind", "AGENT")
        with tracer.start_as_current_span(sc.RETRIEVAL_SPAN) as span:
            span.set_attribute("openinference.span.kind", "RETRIEVER")
            for i, chunk in enumerate(chunks):
                span.set_attribute(sc.RETRIEVAL_DOC_ID_FMT.format(i=i), chunk["id"])
                span.set_attribute(f"retrieval.documents.{i}.document.content", chunk["text"])


def main() -> None:
    """Run one of the two steps."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["ingest", "read"])
    parser.add_argument("--index", type=Path, required=True)
    args = parser.parse_args()
    custody = os.environ.get("CTXFLOW_CUSTODY", "off").strip().lower() not in ("", "off")
    if custody and not os.environ.get("CTXFLOW_HMAC_KEY"):
        print("custody without CTXFLOW_HMAC_KEY: no chunk ids or text hashes", file=sys.stderr)
    os.environ.setdefault("CTXFLOW_DETERMINISTIC_IDS", "on")
    provider = ctxflow_otel.init()
    if args.step == "ingest":
        print(f"{ingest(args.index)} chunks written")
    else:
        read(args.index)
        print("3 chunks read")
    provider.shutdown()


if __name__ == "__main__":
    main()
