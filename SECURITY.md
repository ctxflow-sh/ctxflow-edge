# Security policy

## Supported versions

Security fixes go into the latest release of each package of this repository:

| Artifact | Registry |
|---|---|
| `ctxflow-otel`, `ctxflow-semconv`, `langchain-ctxflow`, `ctxflow-haystack` | PyPI |
| `@ctxflow/otel`, `@ctxflow/semconv` | npm |
| `ctxflow/otel`, `ctxflow/otel-openai`, `ctxflow/otel-neuron`, `ctxflow/otel-llphant`, `ctxflow/otel-prism`, `ctxflow/otel-laravel-ai`, `ctxflow/semconv` | Packagist |
| `ghcr.io/ctxflow-sh/ctxflow-collector` | GHCR |

Development pre-releases (`aN` on PyPI, `-alpha.N` and the `dev` tag on npm, Packagist and GHCR) are not supported. Upgrade to the latest release before you report an issue.

## Report a vulnerability

Do not open a public issue, discussion or pull request for a vulnerability.

Report it privately in one of these ways:

- **GitHub:** open the [Security tab of this repository](https://github.com/ctxflow-sh/ctxflow-edge/security) and select **Report a vulnerability**.
- **Email:** [oscar@ctxflow.sh](mailto:oscar@ctxflow.sh), with "Security" in the subject.

Include:

- the package and the version,
- what an attacker can do, and under which conditions,
- the steps to reproduce it, or a proof of concept,
- your name or handle, if you want to be credited.

## What happens next

1. We confirm that we received your report within 5 working days.
2. We investigate, and we tell you if we accept the issue and how we plan to fix it.
3. We release the fix, publish a GitHub security advisory and credit you, unless you ask us not to.

Keep the details private until the fix is released. If we cannot agree on a date, we publish no later than 90 days after your report.

## Scope

In scope: the code of this repository and the artifacts built from it.

Out of scope:

- Vulnerabilities in OpenTelemetry or in another upstream project. Report them to that project. If ctxflow-edge pins or ships the affected version, tell us as well.
- The ctxflow service that receives the data. Report those issues as described in the security policy of the ctxflow core.
