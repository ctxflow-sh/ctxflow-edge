"""Application run by `test_worker_export.py` in a fresh interpreter.

Runs one ingestion whose work happens in worker processes, with the SDK started the way an
application does (`ctxflow_otel.init()`, nothing else), and prints the parent trace and span id of
the run as a JSON line.

Usage: `python worker_export_app.py <llamaindex|llamaindex-async|unstructured> <start-method>`.
"""

import asyncio
import json
import multiprocessing
import sys
import tempfile
import types
from pathlib import Path

import ctxflow_otel
from opentelemetry import trace

DOCUMENTS = 4
TEXT = "A sentence about ingestion in worker processes. " * 40


def run_llamaindex(use_async: bool) -> None:
    """`IngestionPipeline(num_workers=2)` over a splitter, with the level 1 stage."""
    from ctxflow_otel.ingest.llamaindex import ctxflow_transformations
    from llama_index.core import Document
    from llama_index.core.ingestion import IngestionPipeline
    from llama_index.core.node_parser import SentenceSplitter

    pipeline = IngestionPipeline(
        transformations=ctxflow_transformations([SentenceSplitter(chunk_size=64, chunk_overlap=0)]),
        disable_cache=True,
    )
    documents = [
        Document(text=f"{TEXT} {i}", id_=f"worker-doc-{i}", metadata={"file_path": f"doc-{i}.md"})
        for i in range(DOCUMENTS)
    ]
    if use_async:
        asyncio.run(pipeline.arun(documents=documents, num_workers=2))
    else:
        pipeline.run(documents=documents, num_workers=2)


def silence_unstructured_grpc_exporter() -> None:
    """Give `unstructured-ingest` a no-op gRPC span exporter.

    With an OTLP endpoint in the environment it builds its own gRPC exporter for a tracer provider
    it cannot install (ours is already global), and that exporter is not a dependency here. Only
    the SDK's HTTP exporter is under test. Called at import time: a spawned worker imports this
    file as its `__main__` and needs the same stub.
    """
    from opentelemetry.sdk.trace.export import SpanExporter

    module = types.ModuleType("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
    module.OTLPSpanExporter = type("OTLPSpanExporter", (SpanExporter,), {})  # type: ignore[attr-defined]
    sys.modules[module.__name__] = module


silence_unstructured_grpc_exporter()


def run_unstructured() -> None:
    """The `unstructured-ingest` pipeline over Markdown files with `num_processes=2`."""
    import unstructured_ingest.processes.connectors  # noqa: F401  (fills the connector registry)
    from unstructured_ingest.interfaces import ProcessorConfig
    from unstructured_ingest.pipeline.pipeline import Pipeline
    from unstructured_ingest.processes.chunker import ChunkerConfig
    from unstructured_ingest.processes.connectors.local import (
        LocalConnectionConfig,
        LocalDownloaderConfig,
        LocalIndexerConfig,
        LocalUploaderConfig,
    )
    from unstructured_ingest.processes.partitioner import PartitionerConfig

    with tempfile.TemporaryDirectory(prefix="ctxflow-workers-") as scratch_name:
        scratch = Path(scratch_name)
        source = scratch / "src"
        source.mkdir()
        for i in range(DOCUMENTS):
            (source / f"doc-{i}.md").write_text(f"# Title {i}\n\n{TEXT}\n")
        Pipeline.from_configs(
            context=ProcessorConfig(
                work_dir=str(scratch / "work"), num_processes=2, reprocess=True, raise_on_error=True
            ),
            indexer_config=LocalIndexerConfig(input_path=str(source), recursive=True),
            downloader_config=LocalDownloaderConfig(),
            source_connection_config=LocalConnectionConfig(),
            partitioner_config=PartitionerConfig(strategy="fast"),
            chunker_config=ChunkerConfig(chunking_strategy="by_title", chunk_max_characters=500),
            uploader_config=LocalUploaderConfig(output_dir=str(scratch / "out")),
        ).run()


def main() -> None:
    """Start the SDK, run the ingestion under a root span, print the root ids."""
    library, method = sys.argv[1], sys.argv[2]
    multiprocessing.set_start_method(method)
    ctxflow_otel.init()
    with trace.get_tracer("worker-export-app").start_as_current_span("app.root") as root:
        if library == "unstructured":
            run_unstructured()
        else:
            run_llamaindex(library == "llamaindex-async")
        context = root.get_span_context()
    print(
        json.dumps({"trace_id": f"{context.trace_id:032x}", "span_id": f"{context.span_id:016x}"})
    )


if __name__ == "__main__":
    main()
