"""The spike's Unstructured scenario on the ctxflow extra: `unstructured-ingest`, no spans of ours.

The spike ran `unstructured-ingest local ... --strategy fast --chunking-strategy by_title
--chunk-max-characters 500 --chunk-combine-text-under-n-chars 150` into pgvector. Here the same
pipeline runs from Python into a local directory of JSON files (no database, no embedding model:
the `huggingface` extra pulls torch). Only the Markdown files are ingested (the `md` extra is
what is installed; PDF and DOCX need `unstructured[pdf,docx]`).

Scenario of the spike: v1, v1 again, v2, v3. Prints one JSON line with M1, M2, span counts and the
custody check. Run from the repo root:
`uv run python examples/ingest/run_unstructured.py --ids deterministic`.
"""

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
STEPS = [("v1", False), ("v1", True), ("v2", False), ("v3", False)]


def stage_markdown(corpus: Path, version: str, into: Path) -> Path:
    """Copy the Markdown files of a corpus version, keeping their relative paths."""
    target = into / version
    for file in sorted((corpus / version).rglob("*.md")):
        destination = target / file.relative_to(corpus / version)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, destination)
    return target


def run_pipeline(source: Path, work: Path, output: Path) -> None:
    """The spike's pipeline: local source -> partition (fast) -> by_title 500/150 -> local files."""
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

    Pipeline.from_configs(
        context=ProcessorConfig(
            work_dir=str(work), num_processes=1, reprocess=True, raise_on_error=True
        ),
        indexer_config=LocalIndexerConfig(input_path=str(source), recursive=True),
        downloader_config=LocalDownloaderConfig(),
        source_connection_config=LocalConnectionConfig(),
        partitioner_config=PartitionerConfig(strategy="fast"),
        chunker_config=ChunkerConfig(
            chunking_strategy="by_title",
            chunk_max_characters=500,
            chunk_combine_text_under_n_chars=150,
        ),
        uploader_config=LocalUploaderConfig(output_dir=str(output)),
    ).run()


def read_chunks(output: Path) -> list[dict[str, Any]]:
    """The chunks the local destination wrote (one JSON file of elements per source file)."""
    chunks: list[dict[str, Any]] = []
    for file in sorted(output.rglob("*.json")):
        chunks.extend(json.loads(file.read_text()))
    return chunks


def main() -> None:
    """Run the four ingestions and print the result."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ids", choices=["default", "deterministic"], required=True)
    cli.add_argument("--corpus", type=Path, default=HERE / "corpus")
    args = cli.parse_args()

    os.environ["OTEL_TRACES_EXPORTER"] = "none"
    os.environ["CTXFLOW_DETERMINISTIC_IDS"] = "on" if args.ids == "deterministic" else "off"

    import ctxflow_otel

    provider = ctxflow_otel.init()  # before the first `unstructured` import

    from ctxflow_otel.ingest.common import source_version
    from ingest_metrics import Ledger, SpanCapture, format_ratio

    capture = SpanCapture(provider)
    ledger = Ledger()
    texts: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ctxflow-unst-") as scratch_name:
        scratch = Path(scratch_name)
        for step, (version, rerun) in enumerate(STEPS):
            source = stage_markdown(args.corpus, version, scratch / "src")
            output = scratch / f"out-{step}"
            with source_version(version):
                run_pipeline(source, scratch / f"work-{step}", output)
            chunks = read_chunks(output)
            texts += [str(chunk["text"]) for chunk in chunks]
            snapshot = {
                str(chunk["element_id"]): {
                    "ctxflow.source_id": chunk["metadata"].get("ctxflow.source_id"),
                    "ctxflow.source_version": chunk["metadata"].get("ctxflow.source_version"),
                }
                for chunk in chunks
            }
            if rerun:
                ledger.record_reingest(ledger.seen, snapshot, version)
            ledger.observe(snapshot)
    m1_hits, m1_total = ledger.m1()
    m2_hits, m2_total = ledger.m2()
    print(
        json.dumps(
            {
                "ids": args.ids,
                "m1": [m1_hits, m1_total],
                "m2": [m2_hits, m2_total],
                "m1_text": format_ratio(m1_hits, m1_total),
                "spans": capture.counts(),
                "custody_leaks": capture.leaks(texts),
            }
        )
    )


if __name__ == "__main__":
    main()
