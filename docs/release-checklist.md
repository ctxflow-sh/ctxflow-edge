# Release checklist

For the maintainer. Agents prepare a release on a branch; **you** merge, tag and upload. `.github/workflows/release.yml` runs on the tag. Example values are for `v0.2.0`; replace them for the next release. The commands are POSIX shell: run them in `bash` (not fish).

What one release publishes:

| Artifact | Where | Who uploads |
|---|---|---|
| `ctxflow-semconv` 0.2.0 (wheel + sdist) | PyPI | you, from the workflow artifact `dist` (section 5) |
| `ctxflow-otel` 0.2.0 (wheel + sdist), requires `ctxflow-semconv>=0.2,<0.3` | PyPI | you, same artifact |
| `ghcr.io/oscarrollo/ctxflow-collector`, tags `0.2.0` and `0.2`, `linux/amd64` + `linux/arm64` | GHCR | the workflow (`images` job) |

There is no `latest` image tag. The workflow does not upload to PyPI and does not create a GitHub Release.

## 0. One-time setup

- [ ] **PyPI** account with 2FA. Create an API token: scope "Entire account" for the first upload (the projects `ctxflow-semconv` and `ctxflow-otel` do not exist yet), then replace it with one token per project. Keep it only in your shell (`export UV_PUBLISH_TOKEN=pypi-...`). Never commit it, never store it as a repository secret.
- [ ] **GitHub Actions**: repository Settings > Actions > General: actions are allowed, and "Workflow permissions" does not block the `GITHUB_TOKEN` (the `images` job asks for `packages: write` itself).
- [ ] **GHCR visibility** (after the **first** run that pushes the image): a new package is private, and customers then need a login to pull. Profile > Packages > `ctxflow-collector` > Package settings > Danger Zone > Change visibility > **Public**. Under "Manage Actions access", the repository `ctxflow-edge` must have the **Write** role (a workflow push with `GITHUB_TOKEN` adds it; check it is there, or later pushes fail with `denied`). A public package can stay linked to the private repository; the link is only visible to you.
- [ ] Optional: a TestPyPI account and token for a rehearsal (`make publish-test`, see the README).

## 1. Which branch is tagged

Releases are tagged on **`main`**. Work lands on `integration/f1` through pull requests; `integration/f1` reaches `main` through one pull request per release (as with #37 and #39). CI (`ci.yml`) runs on that pull request and again on the push to `main`. Do not tag `integration/f1` or a feature branch: `release.yml` does not check the branch, so you are the check.

## 2. Pre-flight (on the release pull request, then on `main`)

- [ ] The release branch (`chore/release-0.2.0`) is merged into `integration/f1`, and the pull request `integration/f1` > `main` is open with **CI green** (jobs `gates` 3.12 and 3.13, `collector`, `quality`, `collector-image`).
- [ ] Versions agree (the `verify` job checks the same thing after you tag):

  ```sh
  grep -n '^version' packages/semconv/pyproject.toml packages/otel/pyproject.toml   # 0.2.0, 0.2.0
  grep -n '^  version' collector/builder-config.yaml                                # 0.2.0
  grep -n 'ctxflow-semconv>=' packages/otel/pyproject.toml                          # >=0.2,<0.3
  grep -n '^ARG VERSION' collector/Dockerfile                                       # 0.2.0 (default only; the workflow passes the tag)
  ```

- [ ] **CHANGELOG dates.** The three CHANGELOGs carry `## [0.2.0] - YYYY-MM-DD`. Put the release date in the last commit before the tag (on the release pull request branch, or as a commit on `main`):

  ```sh
  DATE=$(date +%F)
  sed -i "s/^## \[0.2.0\] - YYYY-MM-DD$/## [0.2.0] - $DATE/" \
    packages/semconv/CHANGELOG.md packages/otel/CHANGELOG.md collector/CHANGELOG.md
  grep -n '^## \[0.2.0\]' packages/*/CHANGELOG.md collector/CHANGELOG.md   # three lines with $DATE
  git commit -am "CHANGELOGs: 0.2.0 released $DATE"
  ```

  The sdists ship the CHANGELOG as it is in the tagged commit, so do this before the tag.
- [ ] Local gates on the commit you will tag (clean checkout):

  ```sh
  uv sync --all-packages --locked
  make check quality test build                 # build: dist/ has 2 wheels + 2 sdists, twine check passes
  make collector-validate collector-test        # needs Go
  docker build -f collector/Dockerfile -t ctxflow-collector:pre .   # remove it afterwards
  ```

- [ ] **Core and semconv.** Since ADR-015 the core ignores `ctxflow.*` keys it does not know (it counts them on Data received), so the SDK can be released before the core syncs the 0.2.0 semconv. This is **not blocking**; the sync is a post-release step (section 6).
- [ ] **docs.ctxflow.sh resolves.** The PyPI pages link to `https://ctxflow.sh`, `https://docs.ctxflow.sh` and `https://docs.ctxflow.sh/reference/changelogs/`. PyPI metadata cannot change after the upload, so publish the docs site (Cloudflare Pages, custom domain `docs.ctxflow.sh`) before or right after the upload.

## 3. Tag

Merge the pull request `integration/f1` > `main`, wait for CI on `main`, then:

```sh
git switch main && git pull --ff-only
git log -1 --oneline                         # the merge commit with the CHANGELOG dates
git tag -a v0.2.0 -m "v0.2.0"
git push origin v0.2.0
```

## 4. Watch the workflow

```sh
gh run list --workflow release.yml -L 1
gh run watch <run-id> --exit-status
```

- [ ] `verify`: the tag is `vMAJOR.MINOR.PATCH` and equals the `ctxflow-semconv` version and `dist.version` of the collector; `ctxflow-otel` has the same MAJOR.MINOR. A mismatch stops the run before anything is pushed: fix it, delete the tag (section 7) and tag again.
- [ ] `dist` (about 1 min): green, artifact `dist` with 4 files.
- [ ] `Push ctxflow-collector to GHCR` (amd64 + arm64, about 10-30 min): green. The Go build cross-compiles; QEMU only runs the final distroless stage.
- [ ] GHCR shows tags `0.2.0` and `0.2`. First release: set the package to **Public** now (section 0).

## 5. Upload to PyPI

From the artifact the workflow built from the tag (not from a local build):

```sh
rm -rf dist-v0.2.0 && gh run download <run-id> -n dist -D dist-v0.2.0
ls dist-v0.2.0                                 # 4 files, all 0.2.0
uvx twine==7.0.0 check dist-v0.2.0/*
export UV_PUBLISH_TOKEN=pypi-...               # PyPI token (section 0)
uv publish dist-v0.2.0/ctxflow_semconv-0.2.0*  # semconv first: ctxflow-otel depends on it
uv publish dist-v0.2.0/ctxflow_otel-0.2.0*
unset UV_PUBLISH_TOKEN
```

A file can be uploaded **once**. If the second command fails after the first succeeded, run it again: nothing is lost. If the first fails halfway, add `--check-url https://pypi.org/simple/` to skip the files already there.

## 6. Post-release checks

```sh
V=/tmp/ctxflow-v020
rm -rf $V && uv venv --python 3.12 $V
uv pip install --python $V/bin/python ctxflow-otel==0.2.0   # from PyPI only, no extra index
uv pip list --python $V/bin/python | grep ctxflow           # ctxflow-otel 0.2.0, ctxflow-semconv 0.2.0
$V/bin/ctxflow-otel check --help
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 $V/bin/python -c "import ctxflow_otel; ctxflow_otel.init().shutdown(); print('ok')"

docker logout ghcr.io                               # pull as a customer: anonymously
docker pull ghcr.io/oscarrollo/ctxflow-collector:0.2.0
docker run --rm ghcr.io/oscarrollo/ctxflow-collector:0.2.0 --version          # ... version 0.2.0
docker buildx imagetools inspect ghcr.io/oscarrollo/ctxflow-collector:0.2.0   # linux/amd64 and linux/arm64
docker inspect ghcr.io/oscarrollo/ctxflow-collector:0.2.0 --format '{{json .Config.Labels}}'
```

- [ ] The PyPI pages (`https://pypi.org/project/ctxflow-otel/`, `.../ctxflow-semconv/`) render the README, show Apache-2.0 and the three links.
- [ ] Run the quickstart (`docs/quickstart.md`, sections 2, 3 and 4A) as a new user would, with the published package and image.
- [ ] **Docs site**: on the page *Release status* (`getting-started/release-status.md` of the site), replace `[COLLECTOR IMAGE]` with `ghcr.io/oscarrollo/ctxflow-collector:0.2.0` and check the versions in the table; deploy the site; `https://docs.ctxflow.sh/getting-started/release-status/` and `https://docs.ctxflow.sh/reference/changelogs/` answer 200.
- [ ] **Core**: `pnpm semconv:sync v0.2.0` in `ctxflow-core` and deploy (not blocking, ADR-015); tag the core if it has its own release.
- [ ] Docs repo: `docs/changelog.md` and the roadmap (M13 T5 done).

## 7. Rollback

- **Tag before anything was published** (`verify` failed, or you stopped the run before `images` pushed):

  ```sh
  git push origin :refs/tags/v0.2.0 && git tag -d v0.2.0
  ```

  Fix on `main`, tag again.
- **PyPI**: a version cannot be replaced or uploaded again, even after a delete. Prefer **yank** over delete: PyPI > project > Manage > Releases > `0.2.0` > Options > Yank, with a reason. A yanked version stays installable when pinned exactly (`==0.2.0`) and is skipped otherwise. Fix with a patch release (`0.2.1`: bump every version `verify` checks, tag `v0.2.1`). Yank `ctxflow-otel` first if only it is broken; yank `ctxflow-semconv` too only if it is broken itself.
- **GHCR**: do not move `0.2.0`; customers pin it. Push a fixed `v0.2.1` (the `0.2` tag then moves to it). Delete a broken version only if it must not be pulled: Package settings > the version > Delete (or `gh api -X DELETE /user/packages/container/ctxflow-collector/versions/<id>`).
- **Wrong content after the image was pushed**: do not reuse `v0.2.0`. Fix on `main`, release `v0.2.1`.
