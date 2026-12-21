# Contributing to ctxflow-edge

Thank you for your interest in ctxflow-edge. This repository holds the OpenTelemetry distributions (Python, Node.js, PHP), the semantic conventions and the collector of ctxflow. It is licensed under the [Apache License 2.0](LICENSE).

## Before you start

- **Small fixes** (a bug, a typo, a missing test): open a pull request directly.
- **New features, new integrations or changes to the semantic conventions**: open an issue first and describe the problem. A short discussion before the code saves work on both sides.
- **Security issues**: do not open a public issue. Follow [SECURITY.md](SECURITY.md).

Everyone who takes part follows the [Code of Conduct](https://github.com/ctxflow-sh/.github/blob/main/CODE_OF_CONDUCT.md).

## Set up and check your change

The tools, the layout and every `make` target are in the [Development section of the README](README.md#development). The short version:

```sh
make install   # Python, Node.js and PHP dependencies
make check     # lint, format, strict type checks, generated files up to date, TS and PHP gates
make quality   # duplication, docs, probable bugs, complexity, dead code, vulnerable dependencies
```

A pull request is ready for review when `make check` and `make quality` pass. CI runs both.

- **Tests.** A fix comes with a test that fails without it. A feature comes with tests at the level where a user meets it (an example or a conformance vector before a unit test).
- **Semantic conventions.** The registry in `packages/semconv/registry/` is the single source. Change it, run `make gen` and commit the generated files in the same pull request. CI fails when they differ (`make gen-check`).
- **Versions.** Do not change `VERSION` or the package versions. They are set when a release is prepared.
- **CHANGELOG.** Do not edit the `CHANGELOG.md` files. They are written when a release is prepared, from the merged pull requests.

## Branches and pull requests

- Fork the repository and create a branch from `staging`.
- Open the pull request against `staging`. `main` only receives releases.
- Keep one topic per pull request. Write the title and the commit messages in English, in the imperative ("Add the Haystack retriever span", not "Added …").
- Describe what changes and why, and how you checked it.

## Sign your commits (DCO)

Every commit must carry a `Signed-off-by` line. With it you certify the [Developer Certificate of Origin 1.1](https://developercertificate.org/): you wrote the change, or you have the right to submit it under the license of this repository.

```sh
git commit -s -m "Fix the span name of streamed calls"
```

The line uses the name and email of your Git configuration (`user.name`, `user.email`). To sign commits you already made on your branch, run `git rebase --signoff staging` and push again. A check on the pull request reports commits without the line.

## License of your contribution

Under section 5 of the Apache License 2.0, a contribution you submit to this repository is licensed under the same Apache License 2.0, with no additional terms. You keep the copyright of your contribution.
