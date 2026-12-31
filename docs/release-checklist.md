# Release checklist

For the maintainer. A release is prepared on a branch; the maintainer merges it and pushes the tag. `.github/workflows/release.yml` runs on the tag `vX.Y.Z` (and on every push to `staging`, for the dev pre-releases of section 8): it checks the versions, pushes the collector image to GHCR, publishes the packages to PyPI and npm with trusted publishing (no token) and pushes the PHP packages to their read-only mirrors, where Packagist reads them. `X.Y.Z` stands for the version of the release. npm starts with `v0.2.2`. The commands are POSIX shell: run them in `bash` (not fish).

What one release publishes:

| Artifact | Where | Who uploads |
|---|---|---|
| `ctxflow-semconv` X.Y.Z (wheel + sdist) | PyPI | the workflow (`pypi-semconv` job, environment `pypi`), from the artifact `dist` |
| `ctxflow-otel` X.Y.Z (wheel + sdist), requires `ctxflow-semconv>=X.Y,<X.(Y+1)` | PyPI | the workflow (`pypi-otel` job, environment `pypi-otel`), same artifact, after `pypi-semconv` |
| `langchain-ctxflow` X.Y.Z (wheel + sdist), requires `ctxflow-otel[langchain]>=X.Y,<X.(Y+1)` | PyPI | the workflow (`pypi-langchain` job, environment `pypi-langchain`), same artifact, after `pypi-otel` |
| `ctxflow-haystack` X.Y.Z (wheel + sdist), requires `ctxflow-otel>=X.Y,<X.(Y+1)` | PyPI | the workflow (`pypi-haystack` job, environment `pypi-haystack`), same artifact, after `pypi-otel` |
| `ghcr.io/ctxflow-sh/ctxflow-collector`, tags `X.Y.Z` and `X.Y`, `linux/amd64` + `linux/arm64` | GHCR | the workflow (`images` job) |
| `@ctxflow/semconv` and `@ctxflow/otel` (from `v0.2.2`), with provenance | npm | the workflow (`npm` job, environment `npm`), from the artifact `npm` (job `npm-pack`), after `images` |
| `ctxflow/semconv`, `ctxflow/otel`, `ctxflow/otel-prism` (from `v0.2.2`), `ctxflow/otel-openai`, `ctxflow/otel-neuron`, `ctxflow/otel-llphant`, `ctxflow/otel-laravel-ai` | Packagist | the workflow (`packagist` job, environment `packagist`) pushes one commit and the tag to each mirror (`ctxflow-sh/ctxflow-php-semconv`, `ctxflow-php-otel`, `ctxflow-php-otel-openai`, `ctxflow-php-otel-neuron`, `ctxflow-php-otel-llphant`, `ctxflow-php-otel-prism`, `ctxflow-php-otel-laravel-ai`), after `images`; Packagist reads the tag from its webhook |

Job order: `verify` > `dist`, `npm-pack` and `images` (in parallel) > `pypi-semconv` > `pypi-otel` > `pypi-langchain`, `pypi-haystack`, `npm` and `packagist` (in parallel with PyPI). No job needs `pypi-langchain` or `pypi-haystack`, so their failure blocks no other package. The registries are last, so a failed image never leaves the packages released alone. There is no `latest` image tag and no GitHub Release.

## 0. One-time setup (before the first release)

### 0.1 PyPI: one pending publisher per project

The projects do not exist on PyPI yet. A *pending publisher* lets this workflow create them on its first upload, without any token.

1. Log in to https://pypi.org (account with 2FA). Go to Account settings > **Publishing** (https://pypi.org/manage/account/publishing/).
2. Under "Add a new pending publisher", tab **GitHub**, add these four (click "Add" after each):

   | Field | First publisher | Second publisher | Third publisher | Fourth publisher |
   |---|---|---|---|---|
   | PyPI Project Name | `ctxflow-semconv` | `ctxflow-otel` | `langchain-ctxflow` | `ctxflow-haystack` |
   | Owner | `ctxflow-sh` | `ctxflow-sh` | `ctxflow-sh` | `ctxflow-sh` |
   | Repository name | `ctxflow-edge` | `ctxflow-edge` | `ctxflow-edge` | `ctxflow-edge` |
   | Workflow name | `release.yml` | `release.yml` | `release.yml` | `release.yml` |
   | Environment name | `pypi` | `pypi-otel` | `pypi-langchain` | `pypi-haystack` |

   The environments differ because PyPI refuses two pending publishers with the same owner, repository, workflow and environment.
3. All four appear under "Pending publishers". A pending publisher does not reserve the name: someone else can still take it until the first upload.

After its first release each entry moves to each project (Manage > Publishing) as normal trusted publishers. Nothing else to do.

### 0.2 GitHub: environments `pypi`, `pypi-otel`, `pypi-langchain` and `pypi-haystack`

Repository `ctxflow-edge` > Settings > Environments > **New environment**, four times: names `pypi`, `pypi-otel`, `pypi-langchain` and `pypi-haystack` (exactly the names in the pending publishers). For **each** of them (create them before the first push to `staging` that runs their job: GitHub creates a missing environment on first use **without any protection**):

- **Deployment branches and tags**: "Selected branches and tags" > Add deployment branch or tag rule > Ref type **Tag**, pattern `v*`; and a second rule, Ref type **Branch**, name `staging` (the dev pre-releases, section 8). Only release tags and `staging` can then publish.
- **Required reviewers** (optional, recommended for the first release): add yourself. A reviewer applies to every run of that environment, so each push to `staging` also waits for your approval; remove the reviewer once the flow is trusted. Each publish job then waits on the run page ("Review deployments" > Approve) until you approve: first `pypi` (ctxflow-semconv), then `pypi-otel` (ctxflow-otel), then `pypi-langchain` (langchain-ctxflow) and `pypi-haystack` (ctxflow-haystack). You can check the image before the first approval.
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
   for m in semconv otel otel-openai otel-neuron otel-llphant otel-prism otel-laravel-ai; do
     gh repo create ctxflow-sh/ctxflow-php-$m --public --disable-issues --disable-wiki \
       --description "Read-only mirror of ctxflow-sh/ctxflow-edge for Packagist. Open issues and pull requests there." \
       --homepage https://docs.ctxflow.sh
   done
   ```

2. **One deploy key per mirror, with write access.** The private key goes to a secret of the environment `packagist`, and it never touches the disk for long:

   ```sh
   for m in semconv otel otel-openai otel-neuron otel-llphant otel-prism otel-laravel-ai; do
     d=$(mktemp -d)
     ssh-keygen -q -t ed25519 -N '' -C "ctxflow-edge release" -f "$d/key"
     gh repo deploy-key add "$d/key.pub" -R ctxflow-sh/ctxflow-php-$m --allow-write -t "ctxflow-edge release"
     secret=MIRROR_KEY_$(echo "$m" | tr 'a-z-' 'A-Z_')
     gh secret set "$secret" -R ctxflow-sh/ctxflow-edge --env packagist < "$d/key"
     rm -rf "$d"
   done
   ```

   Create the environment `packagist` first, as in 0.2 (Tag rule `v*`, Branch rule `staging`, optional required reviewer); the secrets are `MIRROR_KEY_SEMCONV`, `MIRROR_KEY_OTEL`, `MIRROR_KEY_OTEL_OPENAI`, `MIRROR_KEY_OTEL_NEURON`, `MIRROR_KEY_OTEL_LLPHANT`, `MIRROR_KEY_OTEL_PRISM` and `MIRROR_KEY_OTEL_LARAVEL_AI`. A package added later needs its mirror, key and secret (steps 1 and 2) before the release that first publishes it, and step 3 after it.
3. **Packagist, after the first release** (the mirrors are empty before it, and Packagist refuses a repository without `composer.json`): log in to https://packagist.org with GitHub (account in the org `ctxflow-sh`), **Submit** each mirror URL (`https://github.com/ctxflow-sh/ctxflow-php-semconv`, then `-otel`, `-otel-openai`, `-otel-neuron`, `-otel-llphant`, `-otel-prism` and `-otel-laravel-ai`). The vendor `ctxflow` is taken by the first submit. With the GitHub login, Packagist adds its webhook to each mirror: later tags update the packages without anything to do (check Profile > "Your packages": no "not auto-updated" warning).
4. Pull requests cannot be disabled on GitHub: close any on a mirror with a pointer to `ctxflow-edge`.
5. Dev pre-releases (section 8) push the mirror branch `staging` and tags `vX.Y.Z-alpha.N`; releases push `main` and `vX.Y.Z`. If the first push to an empty mirror is a dev pre-release, GitHub makes `staging` its default branch: after the first release, set it back with `gh repo edit ctxflow-sh/ctxflow-php-<m> --default-branch main`.

### 0.5 GitHub Actions and GHCR

- [ ] Settings > Actions > General: actions are allowed, and "Workflow permissions" does not block the `GITHUB_TOKEN` (the jobs ask for `packages: write` and `id-token: write` themselves).
- [ ] **GHCR visibility** is set after the first image push (section 4): a new package is private, and customers then need a login to pull.
- [ ] Optional: a TestPyPI account and token for a rehearsal (`make publish-test`, see the README).

## 1. Branches and which one is tagged

- `main`: what is released. Releases are tagged on **`main`**.
- `staging`: integration. `fix/*` and `feature/*` pull requests target `staging`; `VERSION` there is the next version with `-dev` (`X.Y.Z-dev`), and every push publishes a dev pre-release (section 8).
- A release is one pull request `staging` > `main` that sets `VERSION` to the release (`X.Y.Z`, then `make gen lock`) and dates the CHANGELOGs (section 2). CI (`ci.yml`) runs on that pull request and again on the push to `main`. Then the tag (section 3). Do not tag `staging` or a feature branch: `verify` fails when the tagged commit is not on `origin/main`.
- After the tag, merge `main` back into `staging` and move `staging` to the next dev line in the same pull request: `VERSION` = `X.Y.(Z+1)-dev`, `make gen lock`.
- The workflow publishes for tags `vMAJOR.MINOR.PATCH` only (the trigger is `v[0-9]+.[0-9]+.[0-9]+`); the dev tags `vX.Y.Z-alpha.N` live only on the PHP mirrors, never on this repository.

## 2. Pre-flight (on the release pull request, then on `main`)

- [ ] The pull request `staging` > `main` is open with **CI green** (jobs `gates` 3.11, 3.12 and 3.13, `conformance`, `collector`, `quality`, `collector-image`).
- [ ] **Versions agree.** `VERSION` holds `X.Y.Z` and `make gen-check` passes: `tools/version_gen.py` checks every copy of the version (manifests, ranges, collector, examples, goldens), and `verify` checks them again against the tag. To change the version, edit `VERSION` only, then run `make gen lock` and commit.
- [ ] **CHANGELOG dates.** Every CHANGELOG of the release carries `## [X.Y.Z] - YYYY-MM-DD` (from 0.2.1 on, also the JS packages, `packages/semconv-js` and `packages/otel-js`, and the PHP package). Put the release date in the last commit before the tag (on the release pull request branch, or as a commit on `main`):

  ```sh
  DATE=$(date +%F)
  sed -i "s/^## \[X.Y.Z\] - YYYY-MM-DD$/## [X.Y.Z] - $DATE/" \
    packages/*/CHANGELOG.md collector/CHANGELOG.md
  grep -n '^## \[X.Y.Z\]' packages/*/CHANGELOG.md collector/CHANGELOG.md   # one line with $DATE per CHANGELOG
  grep -rn 'YYYY-MM-DD' packages/*/CHANGELOG.md collector/CHANGELOG.md     # nothing
  git commit -am "CHANGELOGs: X.Y.Z released $DATE"
  ```

  The sdists ship the CHANGELOG as it is in the tagged commit, so do this before the tag. `verify` checks the semconv, otel, langchain-ctxflow, ctxflow-haystack, collector, semconv-js, otel-js, otel-php, otel-openai, otel-neuron, otel-llphant, otel-prism and otel-laravel-ai CHANGELOGs: none may have `YYYY-MM-DD`, and each package whose version equals the tag needs a section `## [<version>] - <date>` (the PHP packages are always released at the tag version).
- [ ] Local gates on the commit you will tag (clean checkout):

  ```sh
  uv sync --all-packages --locked
  make check quality test build                 # build: dist/ has 4 wheels + 4 sdists, twine check passes
  make collector-validate                     # needs Go
  docker build -f collector/Dockerfile -t ctxflow-collector:pre .   # remove it afterwards
  ```

- [ ] **Core and semconv.** The core ignores `ctxflow.*` keys it does not know (it counts them on Data received), so the SDK can be released before the core syncs the X.Y.Z semconv. This is **not blocking**; the sync is a post-release step (section 6).
- [ ] **docs.ctxflow.sh resolves.** The PyPI pages link to `https://ctxflow.sh`, `https://docs.ctxflow.sh` and `https://docs.ctxflow.sh/reference/changelogs/`, and PyPI metadata cannot change after the upload: `curl -sI https://docs.ctxflow.sh/reference/changelogs/` answers 200.
- [ ] Section 0 is done (four pending publishers, environments `pypi`, `pypi-otel`, `pypi-langchain`, `pypi-haystack`, `npm` and `packagist`; for npm: repository public, packages created, trusted publishers added less than 48 hours ago with `npm publish` allowed; for Packagist: three mirrors with their deploy keys and secrets).

## 3. Tag

Merge the pull request `staging` > `main`, wait for CI on `main`, then:

```sh
git switch main && git pull --ff-only
git log -1 --oneline                         # the merge commit with the CHANGELOG dates
git tag -a vX.Y.Z -m "vX.Y.Z"
git push origin vX.Y.Z
```

## 4. Watch the workflow

```sh
gh run list --workflow release.yml -L 1
gh run watch <run-id> --exit-status
```

- [ ] `verify` (seconds): the tagged commit is on `origin/main`; the tag is `vMAJOR.MINOR.PATCH` and equals the `ctxflow-semconv` version and `dist.version` of the collector; the repository is public (a private one stops here, before anything is published); `ctxflow-otel`, `langchain-ctxflow` and `ctxflow-haystack` have the same MAJOR.MINOR; `@ctxflow/semconv`, `@ctxflow/otel`, the `@ctxflow/semconv` pin of `@ctxflow/otel` and `SEMCONV_VERSION` equal the tag; each package at the tag version has a dated `## [<version>] - YYYY-MM-DD` CHANGELOG section (real date) and no CHANGELOG keeps the `YYYY-MM-DD` placeholder (semconv, otel, langchain-ctxflow, ctxflow-haystack, collector, semconv-js, otel-js).
- [ ] `dist` (about 1 min): artifact `dist` with 8 files.
- [ ] `npm-pack` (about 1 min): artifact `npm` with `ctxflow-semconv-X.Y.Z.tgz` and `ctxflow-otel-X.Y.Z.tgz`.
- [ ] `Push ctxflow-collector to GHCR` (amd64 + arm64, about 10-30 min). GHCR shows tags `X.Y.Z` and `X.Y`.
- [ ] **First release only: make the image public now.** Profile > Packages > `ctxflow-collector` > Package settings > Danger Zone > Change visibility > **Public**. Under "Manage Actions access" the repository `ctxflow-edge` must have the **Write** role (the first workflow push adds it; without it later pushes fail with `denied`). With required reviewers, do this before you approve the first publish job.
- [ ] `Publish ctxflow-semconv to PyPI`: with a required reviewer, approve it ("Review deployments" > `pypi` > Approve). https://pypi.org/project/ctxflow-semconv/X.Y.Z/ exists.
- [ ] `Publish ctxflow-otel to PyPI` (starts after the semconv job): approve it (`pypi-otel`). https://pypi.org/project/ctxflow-otel/X.Y.Z/ exists.
- [ ] `Publish langchain-ctxflow to PyPI` (starts after the otel job): approve it (`pypi-langchain`). https://pypi.org/project/langchain-ctxflow/X.Y.Z/ exists.
- [ ] `Publish ctxflow-haystack to PyPI` (starts after the otel job): approve it (`pypi-haystack`). https://pypi.org/project/ctxflow-haystack/X.Y.Z/ exists.
- [ ] `Publish @ctxflow/semconv and @ctxflow/otel to npm`: approve it (`npm`). https://www.npmjs.com/package/@ctxflow/otel/v/X.Y.Z exists and shows the provenance badge ("Built and signed on GitHub Actions").
- [ ] `Push the PHP packages to their mirrors (Packagist)`: approve it (`packagist`). Each mirror has the tag `vX.Y.Z`. **First release only:** submit the three mirrors on Packagist now (section 0.4, step 3). https://packagist.org/packages/ctxflow/otel shows X.Y.Z.

## 5. If a step fails

| Failing job | What happened | What to do |
|---|---|---|
| `verify`: "not on origin/main" | You tagged a commit that is not on `main` | Delete the tag (section 7), tag the right commit of `main` |
| `verify`: "does not match" | A version differs from the tag | Delete the tag, fix the version on `main` (pull request), tag again |
| `verify`: "YYYY-MM-DD left in" | CHANGELOG dates not filled | Delete the tag, fill the dates (section 2) on `main`, tag again |
| `dist` | `make build` or `twine check` failed; nothing was published | Read the log, fix on `main`, delete the tag, tag again |
| `images` | Build or push failed; PyPI did not run | Transient (network, registry): "Re-run failed jobs"; the publish jobs run after it. `denied`: check "Manage Actions access" (section 4). A real build error: delete the tag, fix on `main`, tag again (a multi-arch push is one manifest: nothing was tagged `X.Y.Z` yet) |
| A `pypi-*` job: `invalid-publisher` | The OIDC claims do not match the pending publisher of that project | Compare the fields of section 0.1 with the error message (owner, repository, `release.yml`, environment `pypi` for semconv, `pypi-otel` for otel, `pypi-langchain` for langchain-ctxflow, `pypi-haystack` for ctxflow-haystack), fix them on pypi.org, then "Re-run failed jobs". That job uploaded nothing |
| A `pypi-*` job: environment protection | The tag does not match the rule `v*`, or nobody approved | Fix the rule in Settings > Environments > `pypi` / `pypi-otel` / `pypi-langchain` / `pypi-haystack`, re-run; or approve |
| `pypi-otel` failed, `pypi-semconv` green | `ctxflow-semconv` X.Y.Z is on PyPI, `ctxflow-otel` not | Harmless for users (nothing depends on semconv alone). Fix the cause, "Re-run failed jobs" (semconv is skipped as already there) |
| `pypi-langchain` or `pypi-haystack` failed, the others green | Every other package is out, `langchain-ctxflow` (or `ctxflow-haystack`) X.Y.Z not | Fix the cause, "Re-run failed jobs" |
| A publish job failed halfway | Some files of that project are on PyPI, others not | "Re-run failed jobs": `skip-existing` skips the files already there |
| A publish job keeps failing | Trusted publishing does not work | Fallback by hand with a token (below) |
| `npm`: `ENEEDAUTH` or `404 Not Found - PUT` | The trusted publisher of that package is missing, expired (a trusted publisher expires after 2 days without a publish, so after a late fix you need a new one), has other fields than section 0.3, or does not allow `npm publish` | Fix it on npmjs.com (a new one if it expired), then "Re-run failed jobs". That job published nothing for that package |
| `verify`: "The repository is private" | npm provenance needs a public repository; `verify` stops before anything is published | Make it public (section 0.3), delete and push the tag again |
| `npm`: `@ctxflow/semconv` published, `@ctxflow/otel` failed | Half of the npm release is out | Fix the cause, "Re-run failed jobs": the job skips the versions already on npm |
| `packagist`: `secret MIRROR_KEY_... is missing` or `Permission denied (publickey)` | The secret is not in the environment `packagist`, or its deploy key is missing or read-only | Redo section 0.4, step 2 for that mirror, then "Re-run failed jobs": the mirrors that have the tag are skipped |
| `packagist` green, Packagist shows no new version | The webhook of the mirror is missing | Packagist > the package > **Update**; then fix the webhook (section 0.4, step 3) |

Fallback upload by hand, from the artifact the workflow built (needs a PyPI API token, scope "Entire account" for a project that does not exist yet; keep it only in your shell):

```sh
rm -rf dist-vX.Y.Z && gh run download <run-id> -n dist -D dist-vX.Y.Z
ls dist-vX.Y.Z                                     # 8 files, all X.Y.Z
export UV_PUBLISH_TOKEN=pypi-...
uv publish --check-url https://pypi.org/simple/ dist-vX.Y.Z/ctxflow_semconv-X.Y.Z*   # semconv first
uv publish --check-url https://pypi.org/simple/ dist-vX.Y.Z/ctxflow_otel-X.Y.Z*
uv publish --check-url https://pypi.org/simple/ dist-vX.Y.Z/langchain_ctxflow-X.Y.Z*
uv publish --check-url https://pypi.org/simple/ dist-vX.Y.Z/ctxflow_haystack-X.Y.Z*
unset UV_PUBLISH_TOKEN
```

## 6. Post-release checks

The Python 3.11 venv below applies from the first release that supports Python 3.11; for earlier releases use `--python 3.12`.

```sh
V=/tmp/ctxflow-v020
rm -rf $V && uv venv --python 3.11 $V
uv pip install --python $V/bin/python ctxflow-otel==X.Y.Z   # from PyPI only, no extra index
uv pip list --python $V/bin/python | grep ctxflow           # ctxflow-otel X.Y.Z, ctxflow-semconv X.Y.Z
$V/bin/ctxflow-otel check --help
uv pip install --python $V/bin/python langchain-ctxflow==X.Y.Z
$V/bin/python -c "from langchain_ctxflow import CtxflowMiddleware; print('ok')"
uv pip install --python $V/bin/python ctxflow-haystack==X.Y.Z
$V/bin/python -c "from haystack_integrations.components.connectors.ctxflow import instrument_haystack; print('ok')"
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 $V/bin/python -c "import ctxflow_otel; ctxflow_otel.init().shutdown(); print('ok')"

docker logout ghcr.io                               # pull as a customer: anonymously
docker pull ghcr.io/ctxflow-sh/ctxflow-collector:X.Y.Z
docker run --rm ghcr.io/ctxflow-sh/ctxflow-collector:X.Y.Z --version          # ... version X.Y.Z
docker buildx imagetools inspect ghcr.io/ctxflow-sh/ctxflow-collector:X.Y.Z   # linux/amd64 and linux/arm64
docker inspect ghcr.io/ctxflow-sh/ctxflow-collector:X.Y.Z --format '{{json .Config.Labels}}'
```

- [ ] The PyPI pages (`https://pypi.org/project/ctxflow-otel/`, `.../ctxflow-semconv/`, `.../langchain-ctxflow/`, `.../ctxflow-haystack/`) render the README, show Apache-2.0 and the three links.
- [ ] npm, in a clean project (from the registry, no workspace):

  ```sh
  D=$(mktemp -d) && cd "$D" && npm init -y >/dev/null
  npm i @ctxflow/otel@X.Y.Z @opentelemetry/api@~1.10.0
  npm ls @ctxflow/otel @ctxflow/semconv                 # X.Y.Z and X.Y.Z
  npm audit signatures                                  # verified registry signatures and attestations
  OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 node --input-type=module -e "import { init, shutdown } from '@ctxflow/otel'; init(); await shutdown(); console.log('ok')"
  ```

- [ ] Section 0.3, step 5 (tokens disallowed, placeholder removed).
- [ ] Run the [quickstart](https://docs.ctxflow.sh/getting-started/quickstart/) and [Deploy the collector](https://docs.ctxflow.sh/collector/deploy/) as a new user would, with the published package and image.
- [ ] **Docs site**: on the page *Release status*, replace `[COLLECTOR IMAGE]` with `ghcr.io/ctxflow-sh/ctxflow-collector:X.Y.Z` and check the versions in the table; deploy the site; `https://docs.ctxflow.sh/getting-started/release-status/` and `https://docs.ctxflow.sh/reference/changelogs/` answer 200.
- [ ] Downstream consumers of the semconv (the core and the docs): the maintainer syncs them to this version (not blocking).

## 7. Rollback

- **Tag before anything was published** (`verify` or `dist` failed, or you cancelled the run before `images` pushed):

  ```sh
  git push origin :refs/tags/vX.Y.Z && git tag -d vX.Y.Z
  ```

  Fix on `main`, tag again.
- **PyPI**: a version cannot be replaced or uploaded again, even after a delete. Prefer **yank** over delete: PyPI > project > Manage > Releases > `X.Y.Z` > Options > Yank, with a reason. A yanked version stays installable when pinned exactly (`==X.Y.Z`) and is skipped otherwise. Fix with a patch release (`X.Y.(Z+1)`: bump every version `verify` checks, tag `vX.Y.(Z+1)`). Yank `langchain-ctxflow` or `ctxflow-haystack` alone if only it is broken, and `ctxflow-otel` alone if only it is broken; yank `ctxflow-semconv` too only if it is broken itself.
- **npm**: a version cannot be published again, even after `npm unpublish`. Within 72 hours and without dependents, `npm unpublish @ctxflow/otel@X.Y.Z` removes it; otherwise `npm deprecate @ctxflow/otel@X.Y.Z "<reason>"`. Fix with a patch release, as for PyPI.
- **GHCR**: do not move `X.Y.Z`; customers pin it. Push a fixed `vX.Y.(Z+1)` (the `X.Y` tag then moves to it). Delete a broken version only if it must not be pulled: Package settings > the version > Delete (or `gh api -X DELETE /user/packages/container/ctxflow-collector/versions/<id>`).
- **Wrong content after the image was pushed**: do not reuse `vX.Y.Z`. Fix on `main`, release `vX.Y.(Z+1)`.

## 8. Dev pre-releases (push to `staging`)

Every push to `staging` runs `release.yml` with the CI jobs of `ci.yml` first (called as a reusable workflow; `ci.yml` itself does not run on that push), then the same jobs as a release, with these differences:

| | Release (tag `vX.Y.Z` on `main`) | Dev pre-release (push to `staging`, `VERSION` = `X.Y.Z-dev`) |
|---|---|---|
| Version | `X.Y.Z` | `X.Y.Z-alpha.N`, N = `github.run_number` of `release.yml` (unique, increasing; a re-run keeps it). PyPI writes it `X.Y.ZaN` (PEP 440) |
| How it gets into the build | committed (`make gen`) | `make stamp DEV=N` in each build job (`.github/actions/stamp`), never committed |
| `verify` | tag on `main`, versions, CHANGELOG dates | ref is `staging`, `VERSION` ends with `-dev`; no CHANGELOG check |
| PyPI | `X.Y.Z` | `X.Y.ZaN`: `pip install` skips it unless `--pre` or pinned. Pin it, because `--pre` also takes pre-releases of every dependency (`langchain-ctxflow` then does not import): `ctxflow-otel==X.Y.ZaN`, which pulls `ctxflow-semconv>=X.Y.ZaN,<X.(Y+1)`; the same for `langchain-ctxflow==X.Y.ZaN` or `ctxflow-haystack==X.Y.ZaN` and its `ctxflow-otel` |
| npm | dist-tag `latest` | dist-tag `dev` (`npm i @ctxflow/otel@dev`); `latest` does not move |
| Packagist | tag `vX.Y.Z` on the mirror branch `main` | tag `vX.Y.Z-alpha.N` on the mirror branch `staging`; installs need `"minimum-stability": "alpha"` (with `"prefer-stable": true`) in the root `composer.json`, because `ctxflow/otel` requires `ctxflow/semconv ^X.Y.Z-alpha.N` |
| GHCR | `X.Y.Z` and `X.Y` | `X.Y.Z-alpha.N` and `dev` |

The same environments and trusted publishers serve both: nothing to add on PyPI or npm. GitHub needs the Branch rule `staging` on the environments `pypi`, `pypi-otel`, `pypi-langchain`, `pypi-haystack`, `npm` and `packagist` (section 0.2). Before the first push to `staging`, sections 0.1 to 0.5 apply as for a release (for npm, the trusted publisher of each package must allow `npm publish` and expires 48 hours after it is added if nothing is published).

Why `alpha` and not `dev`: Composer refuses a version `X.Y.Z-dev.N` (`-dev` is reserved for branches), so the one pre-release label that PEP 440, npm semver, Composer and Docker all accept and sort below `X.Y.Z` is `alpha`. `SEMCONV_VERSION` (TS, PHP) and the `ctxflow.semconv.version` resource attribute carry the PEP 440 form (`X.Y.ZaN`) on every SDK, so the conformance goldens are the same for every driver.

Dev pre-releases pile up on every registry. They are not deleted; yank or deprecate one only if it is harmful.
