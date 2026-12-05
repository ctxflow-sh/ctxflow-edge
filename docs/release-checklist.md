# Release checklist

For the maintainer. Agents prepare a release on a branch; **you** merge and push the tag. `.github/workflows/release.yml` runs on the tag `vX.Y.Z` (and on every push to `staging`, for the dev pre-releases of section 8): it checks the versions, pushes the collector image to GHCR, publishes the packages to PyPI and npm with trusted publishing (no token) and pushes the PHP packages to their read-only mirrors, where Packagist reads them. Example values are for `v0.2.0`; replace them for the next release. npm starts with `v0.2.2`: its steps use that version. The commands are POSIX shell: run them in `bash` (not fish).

What one release publishes:

| Artifact | Where | Who uploads |
|---|---|---|
| `ctxflow-semconv` 0.2.0 (wheel + sdist) | PyPI | the workflow (`pypi-semconv` job, environment `pypi`), from the artifact `dist` |
| `ctxflow-otel` 0.2.0 (wheel + sdist), requires `ctxflow-semconv>=0.2,<0.3` | PyPI | the workflow (`pypi-otel` job, environment `pypi-otel`), same artifact, after `pypi-semconv` |
| `ghcr.io/ctxflow-sh/ctxflow-collector`, tags `0.2.0` and `0.2`, `linux/amd64` + `linux/arm64` | GHCR | the workflow (`images` job) |
| `@ctxflow/semconv` and `@ctxflow/otel` (from `v0.2.2`), with provenance | npm | the workflow (`npm` job, environment `npm`), from the artifact `npm` (job `npm-pack`), after `images` |
| `ctxflow/semconv`, `ctxflow/otel`, `ctxflow/otel-prism` (from `v0.2.2`) | Packagist | the workflow (`packagist` job, environment `packagist`) pushes one commit and the tag to each mirror (`ctxflow-sh/ctxflow-php-semconv`, `ctxflow-php-otel`, `ctxflow-php-otel-prism`), after `images`; Packagist reads the tag from its webhook |

Job order: `verify` > `dist`, `npm-pack` and `images` (in parallel) > `pypi-semconv` > `pypi-otel`, `npm` and `packagist` (in parallel with PyPI). The registries are last, so a failed image never leaves the packages released alone. There is no `latest` image tag and no GitHub Release.

## 0. One-time setup (before the first release)

### 0.1 PyPI: one pending publisher per project

The projects do not exist on PyPI yet. A *pending publisher* lets this workflow create them on its first upload, without any token.

1. Log in to https://pypi.org (account with 2FA). Go to Account settings > **Publishing** (https://pypi.org/manage/account/publishing/).
2. Under "Add a new pending publisher", tab **GitHub**, add these two (click "Add" after each):

   | Field | First publisher | Second publisher |
   |---|---|---|
   | PyPI Project Name | `ctxflow-semconv` | `ctxflow-otel` |
   | Owner | `ctxflow-sh` | `ctxflow-sh` |
   | Repository name | `ctxflow-edge` | `ctxflow-edge` |
   | Workflow name | `release.yml` | `release.yml` |
   | Environment name | `pypi` | `pypi-otel` |

   The environments differ because PyPI refuses two pending publishers with the same owner, repository, workflow and environment.
3. Both appear under "Pending publishers". A pending publisher does not reserve the name: someone else can still take it until the first upload.

After the first release the two entries move to each project (Manage > Publishing) as normal trusted publishers. Nothing else to do.

### 0.2 GitHub: environments `pypi` and `pypi-otel`

Repository `ctxflow-edge` > Settings > Environments > **New environment**, twice: names `pypi` and `pypi-otel` (exactly the names in the pending publishers). For **each** of them:

- **Deployment branches and tags**: "Selected branches and tags" > Add deployment branch or tag rule > Ref type **Tag**, pattern `v*`; and a second rule, Ref type **Branch**, name `staging` (the dev pre-releases, section 8). Only release tags and `staging` can then publish.
- **Required reviewers** (optional, recommended for the first release): add yourself. A reviewer applies to every run of that environment, so each push to `staging` also waits for your approval; remove the reviewer once the flow is trusted. Each publish job then waits on the run page ("Review deployments" > Approve) until you approve: first `pypi` (ctxflow-semconv), then `pypi-otel` (ctxflow-otel). You can check the image before the first approval.
- No secrets in the environments: trusted publishing needs none.

### 0.3 npm: the packages, their trusted publishers and the environment `npm`

npm has no pending publisher: a trusted publisher can only be added to a package that exists. And a new trusted publisher that has not published within **48 hours** expires (delete it and add a new one). So the first time:

1. **The repository `ctxflow-edge` is public.** npm makes provenance only from a public repository, and the `npm` job publishes with `--provenance`: from a private repository the publish fails.
2. **GitHub environment `npm`**: create it **before the first npm release**, as in 0.2 (Tag rule `v*`, Branch rule `staging`, optional required reviewer, no secrets). If it does not exist, GitHub creates it on first use **without any protection** (no tag rule, no reviewer).
3. **Create the two packages with a placeholder `0.0.0`**, by hand, from an account in the org `ctxflow` with 2FA. Nothing of the real package is in it:

   ```sh
   npm login
   for name in semconv otel; do
     d=$(mktemp -d) && cd "$d"
     printf '{"name":"@ctxflow/%s","version":"0.0.0","description":"Placeholder; install 0.2.2 or later.","license":"Apache-2.0","repository":{"type":"git","url":"git+https://github.com/ctxflow-sh/ctxflow-edge.git"}}\n' "$name" > package.json
     npm publish --access public --tag placeholder
     cd - && rm -rf "$d"
   done
   ```

4. **Trusted publisher, less than 48 hours before you push the tag** (section 3). On npmjs.com, for each of `@ctxflow/semconv` and `@ctxflow/otel`: Settings > Trusted Publisher > **GitHub Actions**: Organization or user `ctxflow-sh`, Repository `ctxflow-edge`, Workflow filename `release.yml`, Environment name `npm`. Under **Allowed actions**, enable **`npm publish`** (a new trusted publisher allows only `npm stage publish`, and the job runs `npm publish`). The fields are case-sensitive and npm does not check them when you save: a mistake shows at publish time as `ENEEDAUTH`. With npm 11.15+ the same is `npm trust github @ctxflow/semconv --file release.yml --repo ctxflow-sh/ctxflow-edge --env npm --allow-publish`.
5. **After the first release** (section 6): for each package, Settings > Publishing access > **Require two-factor authentication and disallow tokens**. The trusted publisher keeps working; nobody can publish with a token. Remove the placeholder: `npm unpublish @ctxflow/semconv@0.0.0` and `npm unpublish @ctxflow/otel@0.0.0` (npm accepts it within 72 hours of its publish; later, `npm deprecate ... "placeholder"`).

From the second release on, nothing: the trusted publishers are validated and do not expire.

### 0.4 Packagist: the mirrors, their deploy keys and the environment `packagist`

Packagist reads one package per repository, from the `composer.json` at its root. Each PHP package has a read-only mirror that only the `packagist` job writes to: one commit per release with the tree of `tools/php_split.py` (an allowlist of files, no monorepo history) and the tag. `python3 tools/php_split.py /tmp/split` shows what each mirror gets.

1. **Create the three mirrors**, public and empty (no README, no license: the first release writes them):

   ```sh
   for m in semconv otel otel-prism; do
     gh repo create ctxflow-sh/ctxflow-php-$m --public --disable-issues --disable-wiki \
       --description "Read-only mirror of ctxflow-sh/ctxflow-edge for Packagist. Open issues and pull requests there." \
       --homepage https://docs.ctxflow.sh
   done
   ```

2. **One deploy key per mirror, with write access.** The private key goes to a secret of the environment `packagist`, and it never touches the disk for long:

   ```sh
   for m in semconv otel otel-prism; do
     d=$(mktemp -d)
     ssh-keygen -q -t ed25519 -N '' -C "ctxflow-edge release" -f "$d/key"
     gh repo deploy-key add "$d/key.pub" -R ctxflow-sh/ctxflow-php-$m --allow-write -t "ctxflow-edge release"
     secret=MIRROR_KEY_$(echo "$m" | tr 'a-z-' 'A-Z_')
     gh secret set "$secret" -R ctxflow-sh/ctxflow-edge --env packagist < "$d/key"
     rm -rf "$d"
   done
   ```

   Create the environment `packagist` first, as in 0.2 (Tag rule `v*`, Branch rule `staging`, optional required reviewer); the secrets are `MIRROR_KEY_SEMCONV`, `MIRROR_KEY_OTEL` and `MIRROR_KEY_OTEL_PRISM`.
3. **Packagist, after the first release** (the mirrors are empty before it, and Packagist refuses a repository without `composer.json`): log in to https://packagist.org with GitHub (account in the org `ctxflow-sh`), **Submit** each mirror URL (`https://github.com/ctxflow-sh/ctxflow-php-semconv`, then `-otel`, then `-otel-prism`). The vendor `ctxflow` is taken by the first submit. With the GitHub login, Packagist adds its webhook to each mirror: later tags update the packages without anything to do (check Profile > "Your packages": no "not auto-updated" warning).
4. Pull requests cannot be disabled on GitHub: close any on a mirror with a pointer to `ctxflow-edge`.
5. Dev pre-releases (section 8) push the mirror branch `staging` and tags `vX.Y.Z-alpha.N`; releases push `main` and `vX.Y.Z`. If the first push to an empty mirror is a dev pre-release, GitHub makes `staging` its default branch: after the first release, set it back with `gh repo edit ctxflow-sh/ctxflow-php-<m> --default-branch main`.

### 0.5 GitHub Actions and GHCR

- [ ] Settings > Actions > General: actions are allowed, and "Workflow permissions" does not block the `GITHUB_TOKEN` (the jobs ask for `packages: write` and `id-token: write` themselves).
- [ ] **GHCR visibility** is set after the first image push (section 4): a new package is private, and customers then need a login to pull.
- [ ] Optional: a TestPyPI account and token for a rehearsal (`make publish-test`, see the README).

## 1. Branches and which one is tagged

- `main`: what is released. Releases are tagged on **`main`**.
- `staging`: integration. `fix/*` and `feature/*` pull requests target `staging`; `VERSION` there is the next patch with `-dev` (`0.3.1-dev`), and every push publishes a dev pre-release (section 8).
- A release is one pull request `staging` > `main` that sets `VERSION` to the release (`0.3.1`, then `make gen lock`) and dates the CHANGELOGs (section 2). CI (`ci.yml`) runs on that pull request and again on the push to `main`. Then the tag (section 3). Do not tag `staging` or a feature branch: `verify` fails when the tagged commit is not on `origin/main`.
- After the tag, merge `main` back into `staging` and move `staging` to the next dev line in the same pull request: `VERSION` = `0.3.2-dev`, `make gen lock`.
- The workflow publishes for tags `vMAJOR.MINOR.PATCH` only (the trigger is `v[0-9]+.[0-9]+.[0-9]+`); the dev tags `vX.Y.Z-alpha.N` live only on the PHP mirrors, never on this repository.

## 2. Pre-flight (on the release pull request, then on `main`)

- [ ] The pull request `staging` > `main` is open with **CI green** (jobs `gates` 3.11, 3.12 and 3.13, `conformance`, `collector`, `quality`, `collector-image`).
- [ ] **Versions agree.** `VERSION` holds `0.2.0` and `make gen-check` passes: `tools/version_gen.py` checks every copy of the version (manifests, ranges, collector, examples, goldens), and `verify` checks them again against the tag. To change the version, edit `VERSION` only, then run `make gen lock` and commit.
- [ ] **CHANGELOG dates.** Every CHANGELOG of the release carries `## [0.2.0] - YYYY-MM-DD` (from 0.2.1 on, also the JS packages, `packages/semconv-js` and `packages/otel-js`, and the PHP package). Put the release date in the last commit before the tag (on the release pull request branch, or as a commit on `main`):

  ```sh
  DATE=$(date +%F)
  sed -i "s/^## \[0.2.0\] - YYYY-MM-DD$/## [0.2.0] - $DATE/" \
    packages/*/CHANGELOG.md collector/CHANGELOG.md
  grep -n '^## \[0.2.0\]' packages/*/CHANGELOG.md collector/CHANGELOG.md   # one line with $DATE per CHANGELOG
  grep -rn 'YYYY-MM-DD' packages/*/CHANGELOG.md collector/CHANGELOG.md     # nothing
  git commit -am "CHANGELOGs: 0.2.0 released $DATE"
  ```

  The sdists ship the CHANGELOG as it is in the tagged commit, so do this before the tag. `verify` checks the semconv, otel, collector, semconv-js, otel-js, otel-php and otel-prism CHANGELOGs: none may have `YYYY-MM-DD`, and each package whose version equals the tag needs a section `## [<version>] - <date>` (the PHP packages are always released at the tag version).
- [ ] Local gates on the commit you will tag (clean checkout):

  ```sh
  uv sync --all-packages --locked
  make check quality test build                 # build: dist/ has 2 wheels + 2 sdists, twine check passes
  make collector-validate                     # needs Go
  docker build -f collector/Dockerfile -t ctxflow-collector:pre .   # remove it afterwards
  ```

- [ ] **Core and semconv.** Since ADR-015 the core ignores `ctxflow.*` keys it does not know (it counts them on Data received), so the SDK can be released before the core syncs the 0.2.0 semconv. This is **not blocking**; the sync is a post-release step (section 6).
- [ ] **docs.ctxflow.sh resolves.** The PyPI pages link to `https://ctxflow.sh`, `https://docs.ctxflow.sh` and `https://docs.ctxflow.sh/reference/changelogs/`, and PyPI metadata cannot change after the upload: `curl -sI https://docs.ctxflow.sh/reference/changelogs/` answers 200.
- [ ] Section 0 is done (two pending publishers, environments `pypi`, `pypi-otel`, `npm` and `packagist`; for npm: repository public, packages created, trusted publishers added less than 48 hours ago with `npm publish` allowed; for Packagist: three mirrors with their deploy keys and secrets).

## 3. Tag

Merge the pull request `staging` > `main`, wait for CI on `main`, then:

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

- [ ] `verify` (seconds): the tagged commit is on `origin/main`; the tag is `vMAJOR.MINOR.PATCH` and equals the `ctxflow-semconv` version and `dist.version` of the collector; the repository is public (a private one stops here, before anything is published); `ctxflow-otel` (Python) has the same MAJOR.MINOR; `@ctxflow/semconv`, `@ctxflow/otel`, the `@ctxflow/semconv` pin of `@ctxflow/otel` and `SEMCONV_VERSION` equal the tag; each package at the tag version has a dated `## [<version>] - YYYY-MM-DD` CHANGELOG section (real date) and no CHANGELOG keeps the `YYYY-MM-DD` placeholder (semconv, otel, collector, semconv-js, otel-js).
- [ ] `dist` (about 1 min): artifact `dist` with 4 files.
- [ ] `npm-pack` (about 1 min): artifact `npm` with `ctxflow-semconv-0.2.2.tgz` and `ctxflow-otel-0.2.2.tgz`.
- [ ] `Push ctxflow-collector to GHCR` (amd64 + arm64, about 10-30 min). GHCR shows tags `0.2.0` and `0.2`.
- [ ] **First release only: make the image public now.** Profile > Packages > `ctxflow-collector` > Package settings > Danger Zone > Change visibility > **Public**. Under "Manage Actions access" the repository `ctxflow-edge` must have the **Write** role (the first workflow push adds it; without it later pushes fail with `denied`). With required reviewers, do this before you approve the first publish job.
- [ ] `Publish ctxflow-semconv to PyPI`: with a required reviewer, approve it ("Review deployments" > `pypi` > Approve). https://pypi.org/project/ctxflow-semconv/0.2.0/ exists.
- [ ] `Publish ctxflow-otel to PyPI` (starts after the semconv job): approve it (`pypi-otel`). https://pypi.org/project/ctxflow-otel/0.2.0/ exists.
- [ ] `Publish @ctxflow/semconv and @ctxflow/otel to npm`: approve it (`npm`). https://www.npmjs.com/package/@ctxflow/otel/v/0.2.2 exists and shows the provenance badge ("Built and signed on GitHub Actions").
- [ ] `Push the PHP packages to their mirrors (Packagist)`: approve it (`packagist`). Each mirror has the tag `v0.2.2`. **First release only:** submit the three mirrors on Packagist now (section 0.4, step 3). https://packagist.org/packages/ctxflow/otel shows 0.2.2.

## 5. If a step fails

| Failing job | What happened | What to do |
|---|---|---|
| `verify`: "not on origin/main" | You tagged a commit that is not on `main` | Delete the tag (section 7), tag the right commit of `main` |
| `verify`: "does not match" | A version differs from the tag | Delete the tag, fix the version on `main` (pull request), tag again |
| `verify`: "YYYY-MM-DD left in" | CHANGELOG dates not filled | Delete the tag, fill the dates (section 2) on `main`, tag again |
| `dist` | `make build` or `twine check` failed; nothing was published | Read the log, fix on `main`, delete the tag, tag again |
| `images` | Build or push failed; PyPI did not run | Transient (network, registry): "Re-run failed jobs"; the publish jobs run after it. `denied`: check "Manage Actions access" (section 4). A real build error: delete the tag, fix on `main`, tag again (a multi-arch push is one manifest: nothing was tagged `0.2.0` yet) |
| `pypi-semconv` or `pypi-otel`: `invalid-publisher` | The OIDC claims do not match the pending publisher of that project | Compare the fields of section 0.1 with the error message (owner, repository, `release.yml`, environment `pypi` for semconv, `pypi-otel` for otel), fix them on pypi.org, then "Re-run failed jobs". That job uploaded nothing |
| `pypi-semconv` or `pypi-otel`: environment protection | The tag does not match the rule `v*`, or nobody approved | Fix the rule in Settings > Environments > `pypi` / `pypi-otel`, re-run; or approve |
| `pypi-otel` failed, `pypi-semconv` green | `ctxflow-semconv` 0.2.0 is on PyPI, `ctxflow-otel` not | Harmless for users (nothing depends on semconv alone). Fix the cause, "Re-run failed jobs" (semconv is skipped as already there) |
| A publish job failed halfway | Some files of that project are on PyPI, others not | "Re-run failed jobs": `skip-existing` skips the files already there |
| A publish job keeps failing | Trusted publishing does not work | Fallback by hand with a token (below) |
| `npm`: `ENEEDAUTH` or `404 Not Found - PUT` | The trusted publisher of that package is missing, expired (a trusted publisher expires after 2 days without a publish, so after a late fix you need a new one), has other fields than section 0.3, or does not allow `npm publish` | Fix it on npmjs.com (a new one if it expired), then "Re-run failed jobs". That job published nothing for that package |
| `verify`: "The repository is private" | npm provenance needs a public repository; `verify` stops before anything is published | Make it public (section 0.3), delete and push the tag again |
| `npm`: `@ctxflow/semconv` published, `@ctxflow/otel` failed | Half of the npm release is out | Fix the cause, "Re-run failed jobs": the job skips the versions already on npm |
| `packagist`: `secret MIRROR_KEY_... is missing` or `Permission denied (publickey)` | The secret is not in the environment `packagist`, or its deploy key is missing or read-only | Redo section 0.4, step 2 for that mirror, then "Re-run failed jobs": the mirrors that have the tag are skipped |
| `packagist` green, Packagist shows no new version | The webhook of the mirror is missing | Packagist > the package > **Update**; then fix the webhook (section 0.4, step 3) |

Fallback upload by hand, from the artifact the workflow built (needs a PyPI API token, scope "Entire account" for a project that does not exist yet; keep it only in your shell):

```sh
rm -rf dist-v0.2.0 && gh run download <run-id> -n dist -D dist-v0.2.0
ls dist-v0.2.0                                     # 4 files, all 0.2.0
export UV_PUBLISH_TOKEN=pypi-...
uv publish --check-url https://pypi.org/simple/ dist-v0.2.0/ctxflow_semconv-0.2.0*   # semconv first
uv publish --check-url https://pypi.org/simple/ dist-v0.2.0/ctxflow_otel-0.2.0*
unset UV_PUBLISH_TOKEN
```

## 6. Post-release checks

The Python 3.11 venv below applies from the first release that supports Python 3.11; for earlier releases use `--python 3.12`.

```sh
V=/tmp/ctxflow-v020
rm -rf $V && uv venv --python 3.11 $V
uv pip install --python $V/bin/python ctxflow-otel==0.2.0   # from PyPI only, no extra index
uv pip list --python $V/bin/python | grep ctxflow           # ctxflow-otel 0.2.0, ctxflow-semconv 0.2.0
$V/bin/ctxflow-otel check --help
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 $V/bin/python -c "import ctxflow_otel; ctxflow_otel.init().shutdown(); print('ok')"

docker logout ghcr.io                               # pull as a customer: anonymously
docker pull ghcr.io/ctxflow-sh/ctxflow-collector:0.2.0
docker run --rm ghcr.io/ctxflow-sh/ctxflow-collector:0.2.0 --version          # ... version 0.2.0
docker buildx imagetools inspect ghcr.io/ctxflow-sh/ctxflow-collector:0.2.0   # linux/amd64 and linux/arm64
docker inspect ghcr.io/ctxflow-sh/ctxflow-collector:0.2.0 --format '{{json .Config.Labels}}'
```

- [ ] The PyPI pages (`https://pypi.org/project/ctxflow-otel/`, `.../ctxflow-semconv/`) render the README, show Apache-2.0 and the three links.
- [ ] npm, in a clean project (from the registry, no workspace):

  ```sh
  D=$(mktemp -d) && cd "$D" && npm init -y >/dev/null
  npm i @ctxflow/otel@0.2.2 @opentelemetry/api@~1.10.0
  npm ls @ctxflow/otel @ctxflow/semconv                 # 0.2.2 and 0.2.2
  npm audit signatures                                  # verified registry signatures and attestations
  OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 node --input-type=module -e "import { init, shutdown } from '@ctxflow/otel'; init(); await shutdown(); console.log('ok')"
  ```

- [ ] Section 0.3, step 5 (tokens disallowed, placeholder removed).
- [ ] Run the [quickstart](https://docs.ctxflow.sh/getting-started/quickstart/) and [Deploy the collector](https://docs.ctxflow.sh/collector/deploy/) as a new user would, with the published package and image.
- [ ] **Docs site**: on the page *Release status* (`getting-started/release-status.md` of the site), replace `[COLLECTOR IMAGE]` with `ghcr.io/ctxflow-sh/ctxflow-collector:0.2.0` and check the versions in the table; deploy the site; `https://docs.ctxflow.sh/getting-started/release-status/` and `https://docs.ctxflow.sh/reference/changelogs/` answer 200.
- [ ] Downstream consumers of the semconv (the core and the docs): the maintainer syncs them to this version (not blocking, ADR-015).

## 7. Rollback

- **Tag before anything was published** (`verify` or `dist` failed, or you cancelled the run before `images` pushed):

  ```sh
  git push origin :refs/tags/v0.2.0 && git tag -d v0.2.0
  ```

  Fix on `main`, tag again.
- **PyPI**: a version cannot be replaced or uploaded again, even after a delete. Prefer **yank** over delete: PyPI > project > Manage > Releases > `0.2.0` > Options > Yank, with a reason. A yanked version stays installable when pinned exactly (`==0.2.0`) and is skipped otherwise. Fix with a patch release (`0.2.1`: bump every version `verify` checks, tag `v0.2.1`). Yank `ctxflow-otel` first if only it is broken; yank `ctxflow-semconv` too only if it is broken itself.
- **npm**: a version cannot be published again, even after `npm unpublish`. Within 72 hours and without dependents, `npm unpublish @ctxflow/otel@0.2.2` removes it; otherwise `npm deprecate @ctxflow/otel@0.2.2 "<reason>"`. Fix with a patch release, as for PyPI.
- **GHCR**: do not move `0.2.0`; customers pin it. Push a fixed `v0.2.1` (the `0.2` tag then moves to it). Delete a broken version only if it must not be pulled: Package settings > the version > Delete (or `gh api -X DELETE /user/packages/container/ctxflow-collector/versions/<id>`).
- **Wrong content after the image was pushed**: do not reuse `v0.2.0`. Fix on `main`, release `v0.2.1`.

## 8. Dev pre-releases (push to `staging`)

Every push to `staging` runs `release.yml` with the CI jobs of `ci.yml` first (called as a reusable workflow; `ci.yml` itself does not run on that push), then the same jobs as a release, with these differences:

| | Release (tag `v0.3.1` on `main`) | Dev pre-release (push to `staging`, `VERSION` = `0.3.1-dev`) |
|---|---|---|
| Version | `0.3.1` | `0.3.1-alpha.N`, N = `github.run_number` of `release.yml` (unique, increasing; a re-run keeps it). PyPI writes it `0.3.1aN` (PEP 440) |
| How it gets into the build | committed (`make gen`) | `make stamp DEV=N` in each build job (`.github/actions/stamp`), never committed |
| `verify` | tag on `main`, versions, CHANGELOG dates | ref is `staging`, `VERSION` ends with `-dev`; no CHANGELOG check |
| PyPI | `0.3.1` | `0.3.1aN`: `pip install` skips it unless `--pre` or pinned (`ctxflow-otel==0.3.1aN`, which pulls `ctxflow-semconv>=0.3.1aN,<0.4`) |
| npm | dist-tag `latest` | dist-tag `dev` (`npm i @ctxflow/otel@dev`); `latest` does not move |
| Packagist | tag `v0.3.1` on the mirror branch `main` | tag `v0.3.1-alpha.N` on the mirror branch `staging`; installs need `"minimum-stability": "alpha"` (with `"prefer-stable": true`) in the root `composer.json`, because `ctxflow/otel` requires `ctxflow/semconv ^0.3.1-alpha.N` |
| GHCR | `0.3.1` and `0.3` | `0.3.1-alpha.N` and `dev` |

The same environments and trusted publishers serve both: nothing to add on PyPI or npm. GitHub needs the Branch rule `staging` on the environments `pypi`, `pypi-otel`, `npm` and `packagist` (section 0.2). Before the first push to `staging`, sections 0.1 to 0.5 apply as for a release (for npm, the trusted publisher of each package must allow `npm publish` and expires 48 hours after it is added if nothing is published).

Why `alpha` and not `dev`: Composer refuses a version `0.3.1-dev.N` (`-dev` is reserved for branches), so the one pre-release label that PEP 440, npm semver, Composer and Docker all accept and sort below `0.3.1` is `alpha`. `SEMCONV_VERSION` (TS, PHP) and the `ctxflow.semconv.version` resource attribute carry the PEP 440 form (`0.3.1aN`) on every SDK, so the conformance goldens are the same for every driver.

Dev pre-releases pile up on every registry. They are not deleted; yank or deprecate one only if it is harmful.
