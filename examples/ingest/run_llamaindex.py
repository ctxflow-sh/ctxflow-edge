"""Run the spike's ingestion scenario (v1, v1 again, v2, v3) in one id mode.

Prints one JSON line with M1, M2, span counts and the content check. Run from the repo root:
`uv run python examples/ingest/run_llamaindex.py --ids deterministic --level 0`.
The id mode is an environment variable read when `init()` runs, so use one process per mode
(`measure.py` does that).
"""

import argparse
import json
import os
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STEPS = [("v1", False), ("v1", True), ("v2", False), ("v3", False)]  # the spike's `make ingest-all`


def main() -> None:
    """Parse the arguments, run the six ingestions and print the result."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ids", choices=["default", "deterministic"], required=True)
    cli.add_argument("--level", type=int, choices=[0, 1], default=0)
    cli.add_argument("--parser", choices=["lightweight", "docling"], default="lightweight")
    cli.add_argument("--corpus", type=Path, default=HERE / "corpus")
    cli.add_argument("--work-dir", type=Path, default=None, help="index directory (default: temp)")
    args = cli.parse_args()

    os.environ["OTEL_TRACES_EXPORTER"] = "none"  # the in-memory exporter below is enough
    os.environ["CTXFLOW_DETERMINISTIC_IDS"] = "on" if args.ids == "deterministic" else "off"

    import ctxflow_otel  # after the environment: init() reads it

    provider = ctxflow_otel.init()
    if args.level == 1:
        # Level 1 alone: drop the level-0 handler so the rows prove `ctxflow_transformations`.
        from ctxflow_otel.ingest import LlamaIndexIngestInstrumentor

        LlamaIndexIngestInstrumentor().uninstrument()
    from ingest_metrics import Ledger, SpanCapture, vector_store_snapshot
    from ingest_pipeline import LocalIndex, ingest_version

    capture = SpanCapture(provider)
    scratch = tempfile.TemporaryDirectory(prefix="ctxflow-ingest-")
    work = args.work_dir or Path(scratch.name)
    index = LocalIndex(work)
    ledger = Ledger()
    texts: list[str] = []
    for version, force in STEPS:
        os.environ["CTXFLOW_SOURCE_ROOT"] = str(args.corpus / version)  # Docling path only
        before = vector_store_snapshot(index.vector_path)
        nodes = ingest_version(
            index,
            args.corpus,
            version,
            level=args.level,
            deterministic=args.ids == "deterministic",
            parser=args.parser,
            force=force,
        )
        texts += [node.get_content() for node in nodes]
        after = vector_store_snapshot(index.vector_path)
        ledger.observe(after)
        if force:
            ledger.record_reingest(before, after, version)

    m1_hits, m1_total = ledger.m1()
    m2_hits, m2_total = ledger.m2()
    print(
        json.dumps(
            {
                "ids": args.ids,
                "level": args.level,
                "parser": args.parser,
                "m1": [m1_hits, m1_total],
                "m2": [m2_hits, m2_total],
                "live_chunks": len(vector_store_snapshot(index.vector_path)),
                "spans": capture.counts(),
                "content_leaks": capture.leaks(texts),
                "span_scopes": capture.scopes(),
                "m2_per_reingest": ledger.reingests,
            }
        )
    )
    scratch.cleanup()


if __name__ == "__main__":
    main()
