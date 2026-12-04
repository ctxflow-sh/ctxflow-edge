"""Write the release version from `VERSION` into every file that has to carry it literally.

`VERSION` (repository root) is the only place to edit the version. Package managers read their
manifests literally (uv_build, npm and Composer have no dynamic version), so the manifests, the
dependency ranges between the packages, the collector build and the examples hold a copy that this
tool writes. Usage: `python tools/version_gen.py` writes them; `--check` fails if any copy differs.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "VERSION"
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class VersionError(Exception):
    """`VERSION` is not MAJOR.MINOR.PATCH, or a copy is not where a rule expects it."""


@dataclass(frozen=True)
class Copy:
    """One copy of the version: `pattern` must match exactly once in `path` (a glob: in each file
    it names, with at least one file). The match becomes `template`, formatted with {version},
    {minor} (MAJOR.MINOR) and {next_minor} (MAJOR.MINOR+1)."""

    path: str
    pattern: str
    template: str


_V = r"[0-9A-Za-z.+-]+"

COPIES = (
    # Python packages and the range of ctxflow-semconv that ctxflow-otel accepts.
    Copy("packages/semconv/pyproject.toml", rf'^version = "{_V}"', 'version = "{version}"'),
    Copy("packages/otel/pyproject.toml", rf'^version = "{_V}"', 'version = "{version}"'),
    Copy(
        "packages/otel/pyproject.toml",
        rf'"ctxflow-semconv>={_V},<{_V}"',
        '"ctxflow-semconv>={version},<{next_minor}"',
    ),
    # npm packages; @ctxflow/otel pins @ctxflow/semconv exactly and reports its own version.
    Copy("packages/semconv-js/package.json", rf'^  "version": "{_V}"', '  "version": "{version}"'),
    Copy("packages/otel-js/package.json", rf'^  "version": "{_V}"', '  "version": "{version}"'),
    Copy(
        "packages/otel-js/package.json",
        rf'"@ctxflow/semconv": "{_V}"',
        '"@ctxflow/semconv": "{version}"',
    ),
    Copy(
        "packages/otel-js/src/version.ts",
        rf'^export const VERSION = "{_V}";',
        'export const VERSION = "{version}";',
    ),
    # Composer: the range of the sibling packages and the version their path repositories give them.
    Copy(
        "packages/otel-php/composer.json",
        rf'"ctxflow/semconv": "\^{_V}"',
        '"ctxflow/semconv": "^{version}"',
    ),
    Copy(
        "packages/otel-php/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    Copy(
        "packages/otel-prism/composer.json",
        rf'"ctxflow/otel": "\^{_V}"',
        '"ctxflow/otel": "^{minor}"',
    ),
    Copy(
        "packages/otel-prism/composer.json",
        rf'"versions": \{{"ctxflow/otel": "{_V}"\}}',
        '"versions": {{"ctxflow/otel": "{version}"}}',
    ),
    Copy(
        "packages/otel-prism/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    # The collector distribution and its image.
    Copy("collector/builder-config.yaml", rf"^  version: {_V}", "  version: {version}"),
    Copy("collector/Dockerfile", rf"^ARG VERSION={_V}$", "ARG VERSION={version}"),
    # Examples and README: what a reader copies.
    Copy("examples/compose/docker-compose.yml", rf"default `{_V}`", "default `{version}`"),
    Copy(
        "examples/compose/docker-compose.yml",
        rf"ctxflow-collector:\$\{{CTXFLOW_TAG:-{_V}\}}",
        "ctxflow-collector:${{CTXFLOW_TAG:-{version}}}",
    ),
    Copy("examples/js/package.json", rf'"@ctxflow/otel": "{_V}"', '"@ctxflow/otel": "{version}"'),
    Copy(
        "examples/php/composer.json",
        rf'"versions": \{{"ctxflow/otel": "{_V}"\}}',
        '"versions": {{"ctxflow/otel": "{version}"}}',
    ),
    Copy(
        "examples/php/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    Copy(
        "examples/php/llphant/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    Copy("README.md", rf"ctxflow-collector:{_V} \.", "ctxflow-collector:{version} ."),
    Copy(
        "README.md", rf"`ctxflow-semconv>={_V},<{_V}`", "`ctxflow-semconv>={version},<{next_minor}`"
    ),
    # The conformance goldens report the semconv version as a resource attribute. `make gen`
    # rewrites the goldens the reference driver plays; the ones only another driver plays are
    # kept by hand, so they are here.
    Copy(
        "conformance/scenarios/*.golden.json",
        rf'("key": "ctxflow\.semconv\.version",\s*"value": \{{\s*"stringValue": "){_V}"',
        r'\g<1>{version}"',
    ),
)


def read_version() -> dict[str, str]:
    """The version of `VERSION` and the values the templates derive from it."""
    raw = VERSION_FILE.read_text(encoding="utf-8").strip()
    m = SEMVER.fullmatch(raw)
    if not m:
        raise VersionError(f"VERSION holds {raw!r}, not MAJOR.MINOR.PATCH")
    major, minor = int(m[1]), int(m[2])
    return {"version": raw, "minor": f"{major}.{minor}", "next_minor": f"{major}.{minor + 1}"}


def render_all() -> dict[Path, str]:
    """Every file with a copy and its expected content."""
    values = read_version()
    texts: dict[Path, str] = {}
    for copy in COPIES:
        paths = sorted(ROOT.glob(copy.path)) if "*" in copy.path else [ROOT / copy.path]
        if not paths:
            raise VersionError(f"{copy.path}: no file")
        for path in paths:
            text = texts.get(path) or path.read_text(encoding="utf-8")
            new_text, count = re.subn(
                copy.pattern, copy.template.format(**values), text, flags=re.M
            )
            if count != 1:
                raise VersionError(
                    f"{path.relative_to(ROOT)}: {count} matches for {copy.pattern} (expected 1)"
                )
            texts[path] = new_text
    return texts


def main() -> int:
    """Write the copies, or (check) report the stale ones."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if a copy differs from VERSION")
    args = parser.parse_args()
    try:
        outputs = render_all()
    except VersionError as exc:
        print(f"version error: {exc}", file=sys.stderr)
        return 1
    stale = [p for p, text in outputs.items() if p.read_text("utf-8") != text]
    if args.check:
        for path in stale:
            print(
                f"stale: {path.relative_to(ROOT)} (edit VERSION only, then run `make gen`)",
                file=sys.stderr,
            )
        return 1 if stale else 0
    for path in stale:
        path.write_text(outputs[path], encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
