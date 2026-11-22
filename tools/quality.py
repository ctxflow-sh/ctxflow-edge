"""Code-quality ratchet: measure what `make check` does not see and compare it to a baseline.

Usage:
    python tools/quality.py check [--fail-stale]   measure, print deltas, fail if a count went up
    python tools/quality.py update                 rewrite the baseline unless a count went up

Metrics (all counts, lower is better): jscpd clones and duplicated-lines percentage, ruff findings
per rule (D1 missing docs, B/SIM/PL/RUF/PERF probable bugs, C901 complexity), excess docstrings
(own AST check), vulture dead code and pip-audit vulnerabilities (new advisory IDs fail the run;
pip-audit does not report severity, so every new advisory is treated as high).

Scope: packages/*/src, tools, examples. Excluded: generated files (`_generated.py`, `generated/`)
and tests (tests are not held to docs or duplication rules).
"""

from __future__ import annotations

import argparse
import ast
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "quality-baseline.json"
REPORT = ROOT / "quality-report.json"

# Pinned: jscpd runs through npx (not in uv.lock); the Python tools are pinned by uv.lock.
JSCPD = "jscpd@5.4.3"
SCOPE = [
    *sorted(str(p.relative_to(ROOT)) for p in ROOT.glob("packages/*/src")),
    "tools",
    "examples",
]
EXCLUDE_GLOBS = ["**/_generated.py", "**/generated/**"]
RUFF_SELECT = "D1,B,SIM,PL,RUF,PERF,C901"
MAX_DOC_LINES = 15

# Goal per metric prefix (from docs/roadmap/calidad-del-codigo.md). `None` = informational.
GOALS: dict[str, str] = {
    "jscpd.duplicated_pct": "< 3",
    "jscpd.clones": "0",
    "ruff.D": "0 (undocumented public code)",
    "ruff.C901": "0 (complexity > 10)",
    "ruff.": "0 (or suppressed with a reason on the line)",
    "excess_docs.": "0",
    "vulture.": "0",
    "pip_audit.": "0 high or critical",
}

Metrics = dict[str, float]


def goal_for(metric: str) -> str:
    """Return the goal text of a metric: the longest matching prefix in GOALS."""
    matches = [p for p in GOALS if metric.startswith(p)]
    return GOALS[max(matches, key=len)] if matches else "-"


def _run(cmd: list[str], ok_codes: tuple[int, ...] = (0, 1)) -> str:
    """Run a command from the repo root and return stdout; fail loudly on tool errors."""
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    if proc.returncode not in ok_codes:
        sys.exit(f"{' '.join(cmd)} failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return proc.stdout


def _as_dict(value: object) -> dict[str, object]:
    """Narrow parsed JSON to an object."""
    if not isinstance(value, dict):
        raise TypeError(f"expected a JSON object, got {type(value).__name__}")
    return value


def _as_list(value: object) -> list[object]:
    """Narrow parsed JSON to an array."""
    if not isinstance(value, list):
        raise TypeError(f"expected a JSON array, got {type(value).__name__}")
    return value


def _as_number(value: object) -> float:
    """Narrow parsed JSON to a number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"expected a number, got {type(value).__name__}")
    return float(value)


def measure_ruff() -> Metrics:
    """Count ruff findings per rule with the extra rule set, without touching the main config."""
    cmd = [
        "uv", "run", "ruff", "check", "--select", RUFF_SELECT,
        "--config", "lint.pydocstyle.convention = 'google'",
        "--config", "lint.mccabe.max-complexity = 10",
        "--no-cache", "--output-format", "json", *SCOPE,
    ]  # fmt: skip
    for glob in EXCLUDE_GLOBS:
        cmd += ["--exclude", glob]
    counts: Metrics = {}
    for item in _as_list(json.loads(_run(cmd))):
        code = str(_as_dict(item)["code"])
        counts[f"ruff.{code}"] = counts.get(f"ruff.{code}", 0) + 1
    return counts


def measure_jscpd() -> Metrics:
    """Run jscpd on Python sources and return the clone count and duplicated-lines percentage."""
    if shutil.which("npx") is None:
        sys.exit("npx not found: install Node to run jscpd")
    with tempfile.TemporaryDirectory() as out:
        cmd = ["npx", "--yes", JSCPD, *SCOPE, "--format", "python", "--reporters", "json",
               "--output", out, "--ignore", ",".join(EXCLUDE_GLOBS), "--silent"]  # fmt: skip
        _run(cmd)
        total = _as_dict(
            _as_dict(json.loads((Path(out) / "jscpd-report.json").read_text()))["statistics"]
        )
    stats = _as_dict(total["total"])
    return {
        "jscpd.clones": _as_number(stats["clones"]),
        "jscpd.duplicated_pct": round(_as_number(stats["percentage"]), 2),
    }


def measure_vulture() -> Metrics:
    """Count dead-code findings at confidence >= 80."""
    out = _run(["uv", "run", "vulture", *SCOPE, "--min-confidence", "80",
                "--exclude", ",".join(EXCLUDE_GLOBS)], ok_codes=(0, 3))  # fmt: skip
    return {"vulture.findings": float(len([ln for ln in out.splitlines() if ln.strip()]))}


def measure_pip_audit() -> tuple[Metrics, list[str]]:
    """Audit the locked dependencies; return the vulnerability count and the advisory IDs."""
    reqs = _run(["uv", "export", "--locked", "--all-packages", "--no-emit-workspace",
                 "--no-hashes", "--quiet"], ok_codes=(0,))  # fmt: skip
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as tmp:
        tmp.write(reqs)
        tmp.flush()
        out = _run(["uv", "run", "pip-audit", "-r", tmp.name, "--no-deps", "--disable-pip",
                    "-f", "json", "--progress-spinner", "off"])  # fmt: skip
    ids: list[str] = []
    for dep in _as_list(_as_dict(json.loads(out))["dependencies"]):
        for vuln in _as_list(_as_dict(dep).get("vulns", [])):
            ids.append(str(_as_dict(vuln)["id"]))
    return {"pip_audit.vulns": float(len(ids))}, sorted(ids)


def _is_excluded(path: Path) -> bool:
    """Tell whether a file is generated and out of scope."""
    parts = path.relative_to(ROOT).parts
    return path.name == "_generated.py" or "generated" in parts


def _code_lines(lines: list[str], start: int, end: int) -> int:
    """Count non-blank, non-comment source lines in the 1-based inclusive range."""
    return sum(1 for ln in lines[start - 1 : end] if ln.strip() and not ln.strip().startswith("#"))


def measure_excess_docs() -> Metrics:
    """Count docstrings over MAX_DOC_LINES lines, or with more lines than the code they document."""
    too_long = 0
    more_than_code = 0
    for scope in SCOPE:
        for path in (ROOT / scope).rglob("*.py"):
            if _is_excluded(path):
                continue
            text = path.read_text()
            lines = text.splitlines()
            for node in ast.walk(ast.parse(text)):
                if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    continue
                first = node.body[0]
                if not (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):  # fmt: skip
                    continue
                doc_lines = (first.end_lineno or first.lineno) - first.lineno + 1
                code = _code_lines(
                    lines, (first.end_lineno or first.lineno) + 1, node.end_lineno or 0
                )
                too_long += doc_lines > MAX_DOC_LINES
                more_than_code += code > 0 and doc_lines > code
    return {
        "excess_docs.over_15_lines": float(too_long),
        "excess_docs.more_doc_than_code": float(more_than_code),
    }


def measure() -> tuple[Metrics, list[str]]:
    """Run every tool; return all metrics and the pip-audit advisory IDs."""
    metrics: Metrics = {}
    metrics |= measure_jscpd()
    metrics |= measure_ruff()
    metrics |= measure_excess_docs()
    metrics |= measure_vulture()
    audit, vuln_ids = measure_pip_audit()
    metrics |= audit
    return metrics, vuln_ids


def load_baseline() -> tuple[Metrics, list[str]]:
    """Read quality-baseline.json (empty when missing)."""
    if not BASELINE.exists():
        return {}, []
    data = _as_dict(json.loads(BASELINE.read_text()))
    metrics = {k: _as_number(v) for k, v in _as_dict(data["metrics"]).items()}
    return metrics, [str(v) for v in _as_list(data["vulnerabilities"])]


def _jsonable(metrics: Metrics) -> dict[str, int | float]:
    """Sort metrics and print whole numbers as ints."""
    return {k: int(v) if v == int(v) else v for k, v in sorted(metrics.items())}


def write_baseline(metrics: Metrics, vuln_ids: list[str]) -> None:
    """Write the baseline file, sorted for stable diffs."""
    doc = {"metrics": _jsonable(metrics), "vulnerabilities": vuln_ids}
    BASELINE.write_text(json.dumps(doc, indent=2) + "\n")


def _fmt(value: float) -> str:
    """Format a count without a trailing .0."""
    return str(int(value)) if value == int(value) else f"{value:.2f}"


def compare(
    cur: Metrics, base: Metrics, cur_ids: list[str], base_ids: list[str]
) -> tuple[list[str], list[str]]:
    """Print the delta table; return (increases, decreases) metric names plus new vuln IDs."""
    up: list[str] = []
    down: list[str] = []
    print(f"{'metric':<36}{'baseline':>10}{'current':>10}{'delta':>8}  goal")
    for name in sorted(set(cur) | set(base)):
        c, b = cur.get(name, 0.0), base.get(name, 0.0)
        mark = " UP" if c > b else (" down" if c < b else "")
        print(f"{name:<36}{_fmt(b):>10}{_fmt(c):>10}{_fmt(c - b):>8}  {goal_for(name)}{mark}")
        if c > b:
            up.append(name)
        elif c < b:
            down.append(name)
    new_ids = sorted(set(cur_ids) - set(base_ids))
    up += [f"new vulnerability {i}" for i in new_ids]
    return up, down


def cmd_check(fail_stale: bool) -> int:
    """Measure, write quality-report.json, compare to the baseline."""
    cur, cur_ids = measure()
    base, base_ids = load_baseline()
    REPORT.write_text(
        json.dumps({"metrics": _jsonable(cur), "vulnerabilities": cur_ids}, indent=2) + "\n"
    )
    up, down = compare(cur, base, cur_ids, base_ids)
    if up:
        print(f"\nFAIL: increased: {', '.join(up)}")
        return 1
    if down:
        print(f"\nMetrics went down: {', '.join(down)}. Run `make quality-update`.")
        return 1 if fail_stale else 0
    print("\nOK: no metric increased.")
    return 0


def cmd_update() -> int:
    """Rewrite the baseline unless a metric increased."""
    cur, cur_ids = measure()
    base, base_ids = load_baseline()
    up, _ = compare(cur, base, cur_ids, base_ids) if base else ([], [])
    if up:
        print(f"\nRefusing to update: increased: {', '.join(up)}")
        return 1
    write_baseline(cur, cur_ids)
    print(f"\nWrote {BASELINE.name}.")
    return 0


def main() -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check")
    check.add_argument(
        "--fail-stale", action="store_true", help="fail when the baseline is higher than actual"
    )
    sub.add_parser("update")
    args = parser.parse_args()
    return cmd_check(args.fail_stale) if args.cmd == "check" else cmd_update()


if __name__ == "__main__":
    sys.exit(main())
