"""Build the trees of the PHP packages for their read-only mirrors (one repository each).

Packagist reads one package per repository, from the `composer.json` at its root. The release
workflow commits each tree to its mirror and tags it (`.github/workflows/release.yml`, job
`packagist`).

Usage: `python tools/php_split.py OUT_DIR` writes `OUT_DIR/<mirror>/` for each package and prints
one `<mirror> <package>` line per package, in publish order (a package after its dependencies).

Only the files listed here reach a mirror (an allowlist: a new file in the monorepo is not
published by accident). The path repositories of the monorepo (`../semconv`, `../otel-php`) are
removed: on Packagist the dependencies resolve by name.
"""

from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONOREPO = "https://github.com/ctxflow-sh/ctxflow-edge"


@dataclass(frozen=True)
class PhpPackage:
    """A Composer package of the monorepo and the files its mirror gets."""

    name: str  # Composer name
    mirror: str  # repository in the ctxflow-sh organization
    source: str  # directory in the monorepo
    files: dict[str, str]  # path in the mirror -> path in `source` (a file or a directory)


PACKAGES = (
    PhpPackage(
        name="ctxflow/semconv",
        mirror="ctxflow-php-semconv",
        source="packages/semconv",
        files={
            "composer.json": "composer.json",
            "generated/php": "generated/php",
            "README.md": "README.php.md",
            "CHANGELOG.md": "CHANGELOG.md",
            "LICENSE": "LICENSE",
        },
    ),
    PhpPackage(
        name="ctxflow/otel",
        mirror="ctxflow-php-otel",
        source="packages/otel-php",
        files={
            f: f for f in ("composer.json", "src", "README.md", "CHANGELOG.md", "LICENSE", "NOTICE")
        },
    ),
    PhpPackage(
        name="ctxflow/otel-openai",
        mirror="ctxflow-php-otel-openai",
        source="packages/otel-openai",
        files={
            f: f for f in ("composer.json", "src", "README.md", "CHANGELOG.md", "LICENSE", "NOTICE")
        },
    ),
    PhpPackage(
        name="ctxflow/otel-neuron",
        mirror="ctxflow-php-otel-neuron",
        source="packages/otel-neuron",
        files={
            f: f for f in ("composer.json", "src", "README.md", "CHANGELOG.md", "LICENSE", "NOTICE")
        },
    ),
    PhpPackage(
        name="ctxflow/otel-llphant",
        mirror="ctxflow-php-otel-llphant",
        source="packages/otel-llphant",
        files={
            f: f for f in ("composer.json", "src", "README.md", "CHANGELOG.md", "LICENSE", "NOTICE")
        },
    ),
    PhpPackage(
        name="ctxflow/otel-prism",
        mirror="ctxflow-php-otel-prism",
        source="packages/otel-prism",
        files={
            f: f for f in ("composer.json", "src", "README.md", "CHANGELOG.md", "LICENSE", "NOTICE")
        },
    ),
)


def build(package: PhpPackage, out: Path) -> None:
    """Write the mirror tree of `package` to `out` (which must not exist)."""
    src = ROOT / package.source
    out.mkdir(parents=True)
    for dest, rel in package.files.items():
        path = src / rel
        if path.is_dir():
            shutil.copytree(path, out / dest)
        else:
            (out / dest).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, out / dest)

    manifest = json.loads((out / "composer.json").read_text())
    if manifest.get("name") != package.name:
        raise SystemExit(f"{package.source}/composer.json: name is not {package.name}")
    manifest.pop("repositories", None)
    (out / "composer.json").write_text(json.dumps(manifest, indent=4, ensure_ascii=False) + "\n")

    readme = out / "README.md"
    banner = (
        f"> Read-only mirror of `{package.source}` in [ctxflow-sh/ctxflow-edge]({MONOREPO}). "
        "Open issues and pull requests there.\n\n"
    )
    readme.write_text(banner + readme.read_text())


def main() -> None:
    """Build every mirror tree under the output directory."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="directory for the trees (must not exist)")
    args = parser.parse_args()
    if args.out.exists():
        raise SystemExit(f"{args.out} exists")
    for package in PACKAGES:
        build(package, args.out / package.mirror)
        print(package.mirror, package.name)


if __name__ == "__main__":
    main()
