"""Run the reference scenario in every mode: M1, M2, span counts and the content check.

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
REFERENCE = {  # M1 / M2 of the reference scenario
    "default": {"m1": "245/245", "m2": "0/87"},
    "deterministic": {"m1": "158/158", "m2": "87/87"},
}
MANUAL_SPAN_CALLS = re.compile(
    r"start_as_current_span|start_span|ingest_span|opentelemetry|get_tracer"
    r"|ctxflow\.source_|SOURCE_ID|\.id_\s*="
)
INGEST_SCOPE = "ctxflow_otel.ingest"  # the tracer of the extras: no other tracer may emit ingest.*
# Only spans named `ingest.*` are checked: a `step <name>` of the SDK (scope `ctxflow_otel`) is not.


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
        if MANUAL_SPAN_CALLS.search(line)
    ]


def check_targets(rows: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Failures of the targets: M1 full, deterministic M2 full, LlamaIndex = reference, content."""
    problems: list[str] = []
    for name, result in rows:
        label = f"{name} / {result['ids']}"
        m1_hits, m1_total = result["m1"]
        m2_hits, m2_total = result["m2"]
        if m1_total == 0 or m1_hits != m1_total:
            problems.append(f"{label}: M1 {m1_hits}/{m1_total} is not 100 %")
        if result["ids"] == "deterministic" and (m2_total == 0 or m2_hits != m2_total):
            problems.append(f"{label}: M2 {m2_hits}/{m2_total} is not 100 %")
        if name.startswith("LlamaIndex"):
            ref = REFERENCE[result["ids"]]
            got = (f"{m1_hits}/{m1_total}", f"{m2_hits}/{m2_total}")
            if got != (ref["m1"], ref["m2"]):
                problems.append(f"{label}: {got} differs from the reference {tuple(ref.values())}")
        if result["content_leaks"]:
            problems.append(f"{label}: content leaks {result['content_leaks'][:3]}")
        if result["span_scopes"] != [INGEST_SCOPE]:
            problems.append(f"{label}: ingest spans from other tracers {result['span_scopes']}")
    return problems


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

    print("| path | ids | M1 | M2 | reference M1 / M2 | content leaks |")
    print("|---|---|---|---|---|---|")
    for name, result in rows:
        ref = REFERENCE[result["ids"]]
        shown = f"{ref['m1']} / {ref['m2']}" if name.startswith("LlamaIndex") else "n/a"
        print(
            f"| {name} | {result['ids']} | {ratio(result['m1'])} | {ratio(result['m2'])} "
            f"| {shown} | {len(result['content_leaks'])} |"
        )
    print("\nSpans per kind (the whole scenario):")
    for name, result in rows:
        print(f"- {name} / {result['ids']}: {result['spans']}")
    lines = manual_span_lines()
    problems = check_targets(rows)
    problems += [f"manual span or C1 code in the pipeline: {line}" for line in lines]
    print(f"\nManual span calls in the pipeline code: {len(lines)}")
    for line in lines:
        print(f"  {line}")
    print("\nTargets:", "FAILED" if problems else "all met")
    for problem in problems:
        print(f"  FAIL {problem}")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
