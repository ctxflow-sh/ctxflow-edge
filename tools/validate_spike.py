"""Validate the spans of the ctxobs spike against the ctxflow contracts.

Exports `otel_spans` of the spike databases to JSONL, translates the `ctxobs.` prefix to
`ctxflow.`, validates each span's attributes against the JSON Schema and its name against the
registry, and counts attributes that carry content. Exit code is non-zero on any error that is
not a known spike defect, or on any content attribute.

Usage: `python tools/validate_spike.py [--out DIR] [--db-url-base URL] [--known-defects]`
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import ctxflow_semconv
import psycopg
from jsonschema import Draft202012Validator

OLD_PREFIX = "ctxobs."
NEW_PREFIX = "ctxflow."
DEFAULT_URL_BASE = "postgresql://ctxobs:ctxobs@localhost:55432"
DATABASES = ("ctxobs", "ctxobs_n8n", "ctxobs_sql", "ctxobs_unst")
SPAN_CONST = re.compile(r"^[A-Z0-9_]+_SPAN(_FMT|_NAME)?$")

# Known spike defects, as (attribute key, JSON Schema error kind). Enabled by --known-defects and
# reported separately from errors. Keep this list at one entry per defect, with the reason.
KNOWN_DEFECTS: dict[tuple[str, str], str] = {
    (ctxflow_semconv.TURN, "type"): (
        "the spike copies the turn from baggage as a string; the contract says int and "
        "the M04 IdentityProcessor converts it"
    ),
}

type Json = None | bool | int | float | str | list[Json] | dict[str, Json]


@dataclass
class Finding:
    """Errors of one (key, kind) pair: count and one example."""

    count: int = 0
    example: str = ""


@dataclass
class Report:
    """Result of a validation run."""

    spans: Counter[str] = field(default_factory=Counter)
    errors: dict[tuple[str, str], Finding] = field(default_factory=dict)
    known: dict[tuple[str, str], Finding] = field(default_factory=dict)
    content: Counter[str] = field(default_factory=Counter)

    def add(
        self, bucket: dict[tuple[str, str], Finding], key: str, kind: str, example: str
    ) -> None:
        """Count one error of (key, kind), keeping the first example."""
        finding = bucket.setdefault((key, kind), Finding())
        finding.count += 1
        finding.example = finding.example or example


def as_object(value: Json) -> dict[str, Json]:
    """Narrow a JSON value to an object, or an empty one."""
    return value if isinstance(value, dict) else {}


def translate_key(key: str) -> str:
    """Spike key or span name to its ctxflow form."""
    return NEW_PREFIX + key.removeprefix(OLD_PREFIX) if key.startswith(OLD_PREFIX) else key


def export_db(url: str, path: Path) -> int:
    """Write `otel_spans` of one database to JSONL (read-only) and return the row count."""
    query = "SELECT trace_id, span_id, name, attributes FROM otel_spans ORDER BY start_ns"
    n = 0
    with (
        psycopg.connect(url, autocommit=True) as conn,
        conn.cursor() as cur,
        path.open("w", encoding="utf-8") as out,
    ):
        cur.execute("SET default_transaction_read_only = on")
        cur.execute(query)
        for trace_id, span_id, name, attributes in cur:
            row = {"trace_id": trace_id, "span_id": span_id, "name": name, "attributes": attributes}
            out.write(json.dumps(row) + "\n")
            n += 1
    return n


def span_name_matchers() -> list[re.Pattern[str]]:
    """Patterns of the registry span names; a `{name}` placeholder matches any text."""
    values = [
        v
        for k in dir(ctxflow_semconv)
        if SPAN_CONST.match(k) and isinstance(v := getattr(ctxflow_semconv, k), str)
    ]
    return [re.compile(re.escape(v).replace(r"\{name\}", ".+")) for v in values]


def leaks_content(key: str, value: object) -> bool:
    """A `drop` key always leaks; a `filter` key leaks unless it is JSON with only allowed keys."""
    kind = ctxflow_semconv.content_kind(key)
    if kind != "filter":
        return kind == "drop"
    try:
        parsed: object = json.loads(value) if isinstance(value, str) else value
    except json.JSONDecodeError:
        return True
    if not isinstance(parsed, dict):
        return True
    allowed = set(ctxflow_semconv.FILTER_ALLOWED_KEYS)
    patterns = [re.compile(p) for p in ctxflow_semconv.FILTER_ALLOWED_KEY_PATTERNS]
    inner = (translate_key(k) for k in parsed)  # the spike prefix also appears inside the JSON
    return any(k not in allowed and not any(p.fullmatch(k) for p in patterns) for k in inner)


def validate_file(
    db: str,
    path: Path,
    validator: Draft202012Validator,
    names: list[re.Pattern[str]],
    known: bool,
    report: Report,
) -> None:
    """Validate every span of a JSONL file and add the findings to the report."""
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            span = as_object(json.loads(line))
            report.spans[db] += 1
            name = translate_key(str(span.get("name")))
            attrs = {translate_key(k): v for k, v in as_object(span.get("attributes")).items()}
            where = f"{db} {span.get('span_id')}"
            if not any(rx.fullmatch(name) for rx in names):
                report.add(report.errors, name, "span-name", where)
            for key in attrs:
                if leaks_content(key, attrs[key]):
                    report.content[key] += 1
            for err in validator.iter_errors(attrs):
                key = str(err.path[-1]) if err.path else str(err.instance)
                kind = "unknown-key" if err.validator == "propertyNames" else str(err.validator)
                example = f"{where} {name}: {err.message[:100]}"
                bucket = report.known if known and (key, kind) in KNOWN_DEFECTS else report.errors
                report.add(bucket, key, kind, example)


def print_findings(title: str, bucket: dict[tuple[str, str], Finding]) -> None:
    """Print one group of findings, most frequent first."""
    print(f"{title}: {sum(f.count for f in bucket.values())}")
    for (key, kind), f in sorted(bucket.items(), key=lambda kv: -kv[1].count):
        print(f"  {f.count:5d}  {key} [{kind}]  e.g. {f.example}")
        if (key, kind) in KNOWN_DEFECTS:
            print(f"         {KNOWN_DEFECTS[(key, kind)]}")


def main() -> int:
    """Run the validation and print the report."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, help="directory for the JSONL export (default: temp)")
    parser.add_argument(
        "--db-url-base",
        default=os.environ.get("SPIKE_DB_URL_BASE", DEFAULT_URL_BASE),
        help="Postgres URL without database name (env SPIKE_DB_URL_BASE)",
    )
    parser.add_argument(
        "--known-defects",
        action="store_true",
        help="report the documented spike defects separately instead of as errors",
    )
    args = parser.parse_args()

    out: Path = args.out or Path(tempfile.mkdtemp(prefix="ctxflow-spike-"))
    out.mkdir(parents=True, exist_ok=True)
    schema = json.loads(ctxflow_semconv.attributes_schema().read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    names = span_name_matchers()
    report = Report()
    for db in DATABASES:
        path = out / f"{db}.jsonl"
        export_db(f"{args.db_url_base.rstrip('/')}/{db}", path)
        validate_file(db, path, validator, names, args.known_defects, report)

    print(f"exported to {out}")
    print(
        "spans: "
        + ", ".join(f"{db}={report.spans[db]}" for db in DATABASES)
        + f", total={sum(report.spans.values())}"
    )
    print_findings("errors", report.errors)
    if args.known_defects:
        print_findings("known spike defects", report.known)
    print(f"content attributes: {sum(report.content.values())}")
    for key, n in report.content.most_common():
        print(f"  {n:5d}  {key}")
    failed = bool(report.errors) or bool(report.content)
    print("FAIL" if failed else "OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
