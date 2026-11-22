"""Run the migrated spike scenario in every mode and print M1, M2, span counts and custody.

From the repo root: `uv run python examples/ingest/measure.py [--no-docling]`. Each run is its own
process because the id mode is read once, when `init()` runs. The Docling run is skipped (with a
message) when Docling is not installed: `uv sync --all-packages --group docling`.
"""

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SPIKE = {  # informe-spike.md section 2 and informe-unstructured.md section 4
    "default": {"m1": "245/245", "m2": "0/87"},
    "deterministic": {"m1": "158/158", "m2": "87/87"},
}
MANUAL_SPAN_CALLS = re.compile(r"start_as_current_span|start_span|ingest_span")


def run(script: str, *args: str) -> dict[str, Any]:
    """Run one scenario script and return its JSON result (the last stdout line)."""
    done = subprocess.run(
        [sys.executable, str(HERE / script), *args], capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(f"{script} {' '.join(args)} failed:\n{done.stderr[-2000:]}")
    result: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


def ratio(pair: list[int]) -> str:
    """`hits/total = pct %`."""
    hits, total = pair
    return f"{hits}/{total} = {100 * hits / total:.1f} %" if total else "0/0"


def manual_span_lines() -> list[str]:
    """Lines of the pipeline code that create a span by hand (none expected)."""
    pipeline_files = [
        "ingest_pipeline.py",
        "run_llamaindex.py",
        "run_unstructured.py",
    ]
    return [
        f"{name}:{number}: {line.strip()}"
        for name in pipeline_files
        for number, line in enumerate((HERE / name).read_text().splitlines(), 1)
        if MANUAL_SPAN_CALLS.search(line) and not line.lstrip().startswith(("#", '"'))
    ]


def main() -> None:
    """Run all modes and print the tables."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--no-docling", action="store_true", help="skip the Docling parser run")
    args = cli.parse_args()

    rows: list[tuple[str, dict[str, Any]]] = []
    for ids in ("default", "deterministic"):
        for level in ("0", "1"):
            rows.append(
                (
                    f"LlamaIndex level {level}",
                    run("run_llamaindex.py", "--ids", ids, "--level", level),
                )
            )
    docling = importlib.util.find_spec("docling") and importlib.util.find_spec(
        "llama_index.readers.docling"
    )
    if args.no_docling or not docling:
        print("Docling run skipped: uv sync --all-packages --group docling (and drop --no-docling)")
    else:
        for ids in ("default", "deterministic"):
            rows.append(
                (
                    "LlamaIndex level 0 + Docling",
                    run("run_llamaindex.py", "--ids", ids, "--parser", "docling"),
                )
            )
    for ids in ("default", "deterministic"):
        rows.append(("Unstructured pipeline (md)", run("run_unstructured.py", "--ids", ids)))

    print("| path | ids | M1 | M2 | spike M1 / M2 | custody leaks |")
    print("|---|---|---|---|---|---|")
    for name, result in rows:
        spike = SPIKE[result["ids"]]
        shown = f"{spike['m1']} / {spike['m2']}" if name.startswith("LlamaIndex") else "n/a"
        print(
            f"| {name} | {result['ids']} | {ratio(result['m1'])} | {ratio(result['m2'])} "
            f"| {shown} | {len(result['custody_leaks'])} |"
        )
    print("\nSpans per kind (the whole scenario):")
    for name, result in rows:
        print(f"- {name} / {result['ids']}: {result['spans']}")
    lines = manual_span_lines()
    print(f"\nManual span calls in the pipeline code: {len(lines)}")
    for line in lines:
        print(f"  {line}")
    if lines or any(r["custody_leaks"] for _, r in rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
