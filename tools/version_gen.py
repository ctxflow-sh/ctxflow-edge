"""Write the release version from `VERSION` into every file that has to carry it literally.

`VERSION` (repository root) is the only place to edit the version. Package managers read their
manifests literally (uv_build, npm and Composer have no dynamic version), so the manifests, the
dependency ranges between the packages, the collector build and the examples hold a copy that this
tool writes. Usage: `python tools/version_gen.py` writes them; `--check` fails if any copy differs.

`VERSION` holds either a release (`0.3.1`) or the development line of a release (`0.3.1-dev`,
branch `staging`). A development line is the pre-release `alpha.N` of that release:
`0.3.1-alpha.N` for npm, Composer and Docker, `0.3.1aN` (the PEP 440 form of the same version) for
PyPI. It sorts below `0.3.1` in every ecosystem. Composer rejects `-dev.N`, which is why the word
is `alpha`. N is 0 in the committed tree; CI stamps a unique N with `--dev N` before it builds
(`make stamp`, never committed).
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "VERSION"
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)(-dev)?")
DEV_LABEL = "alpha"


class VersionError(Exception):
    """`VERSION` is not MAJOR.MINOR.PATCH[-dev], or a copy is not where a rule expects it."""


@dataclass(frozen=True)
class Copy:
    """One copy of the version: `pattern` must match exactly once in `path` (a glob: in each file
    it names, with at least one file). The match becomes `template`, formatted with the values of
    `read_version`."""

    path: str
    pattern: str
    template: str


_V = r"[0-9A-Za-z.+-]+"

COPIES = (
    # Python packages and the range of ctxflow-semconv that ctxflow-otel accepts.
    Copy("packages/semconv/pyproject.toml", rf'^version = "{_V}"', 'version = "{pep440}"'),
    Copy("packages/otel/pyproject.toml", rf'^version = "{_V}"', 'version = "{pep440}"'),
    Copy(
        "packages/otel/pyproject.toml",
        rf'"ctxflow-semconv>={_V},<{_V}"',
        '"ctxflow-semconv>={pep440},<{next_minor}"',
    ),
    # langchain-ctxflow and the range of ctxflow-otel that it accepts.
    Copy(
        "packages/langchain-ctxflow/pyproject.toml",
        rf'^version = "{_V}"',
        'version = "{pep440}"',
    ),
    Copy(
        "packages/langchain-ctxflow/pyproject.toml",
        rf'"ctxflow-otel\[langchain\]>={_V},<{_V}"',
        '"ctxflow-otel[langchain]>={pep440},<{next_minor}"',
    ),
    # ctxflow-haystack and the range of ctxflow-otel that it accepts.
    Copy(
        "packages/ctxflow-haystack/pyproject.toml",
        rf'^version = "{_V}"',
        'version = "{pep440}"',
    ),
    Copy(
        "packages/ctxflow-haystack/pyproject.toml",
        rf'"ctxflow-otel>={_V},<{_V}"',
        '"ctxflow-otel>={pep440},<{next_minor}"',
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
    # The library instrumentations require the SDK of their own version or later: they use its
    # internal GenAI helpers. ctxflow/otel requires an alpha ctxflow/semconv on a development line:
    # a transitive pre-release needs the minimum-stability of the root (their dev trees).
    *(
        copy
        for name in ("openai", "neuron", "llphant", "prism", "laravel-ai")
        for copy in (
            Copy(
                f"packages/otel-{name}/composer.json",
                rf'"ctxflow/otel": "\^{_V}"',
                '"ctxflow/otel": "^{version}"',
            ),
            Copy(
                f"packages/otel-{name}/composer.json",
                r'"minimum-stability": "[a-z]+"',
                '"minimum-stability": "{stability}"',
            ),
            Copy(
                f"packages/otel-{name}/composer.json",
                rf'"versions": \{{"ctxflow/otel": "{_V}"\}}',
                '"versions": {{"ctxflow/otel": "{version}"}}',
            ),
            Copy(
                f"packages/otel-{name}/composer.json",
                rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
                '"versions": {{"ctxflow/semconv": "{version}"}}',
            ),
        )
    ),
    # The instrumentations that use the semconv constants require it too.
    *(
        Copy(
            f"packages/otel-{name}/composer.json",
            rf'"ctxflow/semconv": "\^{_V}"',
            '"ctxflow/semconv": "^{version}"',
        )
        for name in ("llphant", "prism", "laravel-ai")
    ),
    # PHP e2e scenarios (not published): they install the SDK from the path repositories
    # at this version.
    Copy(
        "e2e/scenarios/*/composer.json",
        rf'^        "ctxflow/otel": "{_V}",',
        '        "ctxflow/otel": "{version}",',
    ),
    Copy(
        "e2e/scenarios/*/composer.json",
        rf'"versions": \{{"ctxflow/otel": "{_V}"\}}',
        '"versions": {{"ctxflow/otel": "{version}"}}',
    ),
    Copy(
        "e2e/scenarios/*/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    *(
        copy
        for scenario, name in (
            ("llphant", "llphant"),
            ("neuron", "neuron"),
            ("openai-php", "openai"),
            ("prism", "prism"),
        )
        for copy in (
            Copy(
                f"e2e/scenarios/{scenario}/composer.json",
                rf'^        "ctxflow/otel-{name}": "{_V}",',
                f'        "ctxflow/otel-{name}": "{{version}}",',
            ),
            Copy(
                f"e2e/scenarios/{scenario}/composer.json",
                rf'"versions": \{{"ctxflow/otel-{name}": "{_V}"\}}',
                f'"versions": {{{{"ctxflow/otel-{name}": "{{version}}"}}}}',
            ),
        )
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
        "examples/js-ai-sdk/package.json",
        rf'"@ctxflow/otel": "{_V}"',
        '"@ctxflow/otel": "{version}"',
    ),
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
        "examples/php/laravel-ai/composer.json",
        rf'"versions": \{{"ctxflow/otel": "{_V}"\}}',
        '"versions": {{"ctxflow/otel": "{version}"}}',
    ),
    Copy(
        "examples/php/laravel-ai/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    Copy(
        "examples/php/llphant/composer.json",
        rf'"versions": \{{"ctxflow/semconv": "{_V}"\}}',
        '"versions": {{"ctxflow/semconv": "{version}"}}',
    ),
    # The SDK specification link of a package README points at the tag of the release, so a
    # reader of a published README sees the spec of that version (`main` on a development line).
    Copy(
        "packages/otel/README.md",
        rf"ctxflow-edge/blob/{_V}/docs/sdk-spec\.md\)\.",
        "ctxflow-edge/blob/{ref}/docs/sdk-spec.md).",
    ),
    Copy(
        "packages/otel-js/README.md",
        rf"ctxflow-edge/blob/{_V}/docs/sdk-spec\.md\)\.",
        "ctxflow-edge/blob/{ref}/docs/sdk-spec.md).",
    ),
    Copy(
        "packages/otel-php/README.md",
        rf"ctxflow-edge/blob/{_V}/docs/sdk-spec\.md\)\.",
        "ctxflow-edge/blob/{ref}/docs/sdk-spec.md).",
    ),
    Copy(
        "packages/otel-js/README.md",
        rf"ctxflow-edge/blob/{_V}/docs/sdk-spec\.md\),",
        "ctxflow-edge/blob/{ref}/docs/sdk-spec.md),",
    ),
    Copy("README.md", rf"ctxflow-collector:{_V} \.", "ctxflow-collector:{version} ."),
    Copy(
        "README.md", rf"`ctxflow-semconv>={_V},<{_V}`", "`ctxflow-semconv>={pep440},<{next_minor}`"
    ),
    # The conformance goldens report the semconv version as a resource attribute, as the Python
    # package reports it (PEP 440). `make gen` rewrites the goldens the reference driver plays; the
    # ones only another driver plays are kept by hand, so they are here.
    Copy(
        "conformance/scenarios/*.golden.json",
        rf'("key": "ctxflow\.semconv\.version",\s*"value": \{{\s*"stringValue": "){_V}"',
        r'\g<1>{pep440}"',
    ),
)


def read_version(dev: int | None = None) -> dict[str, str]:
    """The version of `VERSION` and the values the templates derive from it: {version} (the
    published version: `0.3.1`, or `0.3.1-alpha.N` for a development line, N is `dev`, 0 by
    default), {pep440} (the same in PEP 440: `0.3.1`, or `0.3.1aN`; what Python reports at
    runtime), {minor} (MAJOR.MINOR), {next_minor} (MAJOR.MINOR+1), {stability} (the Composer
    minimum-stability a development tree needs: `stable`, or `alpha`) and {ref} (the git ref of the
    docs a README links to: the tag `v0.3.1` for a release, `main` for a development line). A
    release version refuses
    `dev`."""
    raw = VERSION_FILE.read_text(encoding="utf-8").strip()
    m = SEMVER.fullmatch(raw)
    if not m:
        raise VersionError(f"VERSION holds {raw!r}, not MAJOR.MINOR.PATCH or MAJOR.MINOR.PATCH-dev")
    major, minor = int(m[1]), int(m[2])
    base = f"{major}.{minor}.{m[3]}"
    if m[4]:
        version = f"{base}-{DEV_LABEL}.{dev or 0}"
        pep440 = f"{base}a{dev or 0}"
    elif dev is not None:
        raise VersionError(f"--dev needs a development VERSION (X.Y.Z-dev), not {raw!r}")
    else:
        version = pep440 = base
    return {
        "version": version,
        "pep440": pep440,
        "minor": f"{major}.{minor}",
        "next_minor": f"{major}.{minor + 1}",
        "stability": DEV_LABEL if m[4] else "stable",
        "ref": "main" if m[4] else f"v{version}",
    }


def render_all(dev: int | None = None) -> dict[Path, str]:
    """Every file with a copy and its expected content."""
    values = read_version(dev)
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
    parser.add_argument(
        "--dev", type=int, metavar="N", help="stamp N as the build number of a -dev VERSION (CI)"
    )
    args = parser.parse_args()
    try:
        outputs = render_all(args.dev)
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
