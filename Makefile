.PHONY: stamp test-php test-php-lowest test-php-latest build-js test-js conformance-compare test build publish-test install install-js install-php check-js check-php pack-js lint typecheck fmt gen gen-check lock check collector collector-validate collector-run quality quality-ci quality-update e2e e2e-scenario e2e-up e2e-down

install: install-js install-php
	uv sync --all-packages

# TS and PHP tooling (needs Node 22+ and PHP 8.2+ with Composer; the lockfiles pin the tools).
# PHP has three Composer projects: the root (tooling for the generated code), packages/otel-php (the SDK)
# and packages/otel-prism (ctxflow for Laravel/Prism, which requires the SDK).
# The dev tree of packages/otel-php needs ext-gd, ext-dom, ext-zip and ext-xml (LLPhant -> phpoffice/phpword).
install-js:
	npm ci

install-php:
	composer install --no-interaction --prefer-dist
	composer install --no-interaction --prefer-dist --working-dir=packages/otel-php
	composer install --no-interaction --prefer-dist --working-dir=packages/otel-prism

lint:
	uv run ruff check .
	uv run ruff format --check .

# ctxflow-haystack is in the namespace package `haystack_integrations`: it needs its source root as a base.
HAYSTACK_SRC := packages/ctxflow-haystack/src

typecheck:
	uv run mypy
	MYPYPATH=$(HAYSTACK_SRC) uv run mypy --explicit-package-bases $(HAYSTACK_SRC)/haystack_integrations/components/connectors/ctxflow/*.py

fmt:
	uv run ruff check --fix .
	uv run ruff format .

gen:
	uv run python tools/version_gen.py
	uv run python tools/semconv_gen.py
	uv run python tools/vectors_gen.py
	uv run python conformance/harness.py gen

lock:
	uv lock
	for f in e2e/scenarios/*/pyproject.toml; do [ -e "$$f" ] || continue; (cd "$${f%/*}" && uv lock) || exit 1; done
	for f in e2e/scenarios/*/package.json; do [ -e "$$f" ] || continue; (cd "$${f%/*}" && npm install --package-lock-only --ignore-scripts --no-audit --no-fund) || exit 1; done
	for f in e2e/scenarios/*/composer.json; do [ -e "$$f" ] || continue; (cd "$${f%/*}" && composer update --no-install --minimal-changes --no-scripts --no-interaction) || exit 1; done
	npm install --package-lock-only --ignore-scripts --no-audit --no-fund
	cd packages/otel-php && composer update --no-install --no-scripts --no-interaction 'ctxflow/*'
	cd packages/otel-prism && composer update --no-install --no-scripts --no-interaction 'ctxflow/*'

# CI only, on a -dev VERSION (staging): writes the build number N into every copy of the version, so each
# publish has a unique pre-release (0.3.1-alpha.N). Never commit the result. Run it after `uv sync` and `npm ci`.
#   make stamp DEV=7
stamp:
	@test -n "$(DEV)" || { echo "DEV is empty: make stamp DEV=<build number>"; exit 1; }
	uv run --frozen python tools/version_gen.py --dev $(DEV)
	uv run --frozen python tools/semconv_gen.py

gen-check:
	uv run python tools/version_gen.py --check
	uv run python tools/semconv_gen.py --check
	uv run python tools/vectors_gen.py --check
	uv run python conformance/harness.py gen --check

# TS: strict tsc on the generated constants, ESLint and Prettier. PHP: PHPStan level max and PHP-CS-Fixer.
check-js:
	npm run typecheck
	npm run lint

check-php:
	vendor/bin/phpstan analyse --memory-limit=512M --no-progress
	vendor/bin/php-cs-fixer fix --dry-run --diff
	cd packages/otel-php && composer install --no-interaction --quiet && composer validate --strict && vendor/bin/phpstan analyse --memory-limit=512M --no-progress && vendor/bin/php-cs-fixer fix --dry-run --diff
	cd packages/otel-prism && composer install --no-interaction --quiet && composer validate --strict && vendor/bin/phpstan analyse --memory-limit=512M --no-progress && vendor/bin/php-cs-fixer fix --dry-run --diff

check: lint typecheck gen-check check-js check-php

# The JS packages compiled to dist/ (the SDK imports @ctxflow/semconv from its dist).
build-js:
	npm run build --workspaces --if-present

# Tier 1 of the JS SDK: all the conformance vector files.
test-js: build-js
	npm test --workspace @ctxflow/otel

# Tier 3: every scenario with every driver in conformance/drivers/*/driver.json against its golden, and the
# prompt() cases and vectors with every driver that has a prompt_command.
# A difference prints a diff and fails the target (after all the drivers ran).
conformance-compare: build-js
	@status=0; for dir in conformance/drivers/*/; do \
		uv run python conformance/harness.py compare $$(basename $$dir) || status=1; \
		if grep -q '"prompt_command"' $$dir/driver.json; then \
			uv run python conformance/prompt_harness.py $$(basename $$dir) || status=1; \
		fi; \
	done; exit $$status

# The npm packages @ctxflow/semconv and @ctxflow/otel as tarballs in dist/ (never published from here).
pack-js:
	mkdir -p dist
	npm pack --workspace @ctxflow/semconv --workspace @ctxflow/otel --pack-destination dist

# Tests.
test: test-php
	uv run pytest tests

# PHP SDK: tier 1 (vectors) and tier 2 (the PHP driver against the goldens). Needs `make install-php`.
test-php:
	cd packages/otel-php && composer install --no-interaction --quiet
	cd packages/otel-prism && composer install --no-interaction --quiet
	php packages/otel-php/tests/vectors.php
	uv run python conformance/harness.py compare php

# The same PHP checks against the lowest versions that composer.json allows (the floors must be true).
# LLPhant 1.10.x accepts only openai-php/client 0.19.x, and Composer blocks those versions by a security advisory,
# so LLPhant is removed from the dev tree for this run and the scenario that needs it is skipped. The normal PHP
# job still checks LLPhant at its locked version. composer.json and composer.lock are put back, and vendor/ is
# reinstalled from them.
LOWEST_SCENARIOS = $(filter-out $(NEEDS_LLPHANT) conformance/scenarios/schema.json %.golden.json,$(wildcard conformance/scenarios/*.json))
test-php-lowest:
	cd packages/otel-php && cp composer.json composer.json.bak && cp composer.lock composer.lock.bak && cd ../otel-prism && cp composer.lock composer.lock.bak && \
		{ cd ../otel-php && composer remove --dev theodo-group/llphant --no-update --no-interaction --quiet && \
		composer update --prefer-lowest --no-interaction --quiet && php tests/vectors.php && \
		$(PHPSTAN_NO_LLPHANT_NEON) && vendor/bin/phpstan analyse --memory-limit=512M --no-progress -c phpstan.no-llphant.neon && \
		cd ../otel-prism && composer update --prefer-lowest --no-interaction --quiet && \
		vendor/bin/phpstan analyse --memory-limit=512M --no-progress && cd ../.. && uv run python conformance/harness.py compare php $(LOWEST_SCENARIOS); }; \
		status=$$?; cd $(CURDIR)/packages/otel-php && rm -f phpstan.no-llphant.neon && mv composer.json.bak composer.json && mv composer.lock.bak composer.lock && composer install --no-interaction --quiet; \
		cd $(CURDIR)/packages/otel-prism && mv composer.lock.bak composer.lock && composer install --no-interaction --quiet; exit $$status

# The same PHP checks with openai-php/client at the latest version that composer.json allows. LLPhant pins that
# library to 0.19.x, so it is removed from the dev tree for this run and the scenarios that need it are skipped.
# Guzzle is taken at the latest too (8.x). packages/otel-prism has its own vendor/ tree (Guzzle 7); loaded next to the
# Guzzle 8 tree of otel-php it fatals (mixed vendor trees), so the Prism scenario is skipped as well.
# composer.json and composer.lock are put back, and vendor/ is reinstalled from them.
NEEDS_LLPHANT := conformance/scenarios/llphant-chat.json conformance/scenarios/llphant-providers.json
# PHPStan config without the LLPhant code, for the runs that remove LLPhant from the dev tree.
PHPSTAN_NO_LLPHANT_NEON := printf 'includes:\n\t- phpstan.neon\nparameters:\n\texcludePaths:\n\t\t- src/Instrumentation/LLPhant\n\t\t- ../../examples/php/llphant\n\t\t- ../../conformance/drivers/php/llphant.php\n' > phpstan.no-llphant.neon
NEEDS_PRISM_VENDOR := conformance/scenarios/prism-openai-chat.json
LATEST_SCENARIOS := $(filter-out $(NEEDS_LLPHANT) $(NEEDS_PRISM_VENDOR) conformance/scenarios/schema.json %.golden.json,$(wildcard conformance/scenarios/*.json))
test-php-latest:
	cd packages/otel-php && cp composer.json composer.json.bak && cp composer.lock composer.lock.bak && \
		{ composer remove --dev theodo-group/llphant --no-interaction --quiet && \
		composer update openai-php/client guzzlehttp/guzzle --with-all-dependencies --no-interaction --quiet && \
		composer show openai-php/client | grep -E '^versions' && composer show guzzlehttp/guzzle | grep -E '^versions' && php tests/vectors.php && \
		$(PHPSTAN_NO_LLPHANT_NEON) && \
		vendor/bin/phpstan analyse --memory-limit=512M --no-progress -c phpstan.no-llphant.neon && cd ../.. && uv run python conformance/harness.py compare php $(LATEST_SCENARIOS); }; \
		status=$$?; cd $(CURDIR)/packages/otel-php && rm -f phpstan.no-llphant.neon && mv composer.json.bak composer.json && mv composer.lock.bak composer.lock && composer install --no-interaction --quiet; exit $$status

# Collector version: change together in this file, collector/builder-config.yaml
# (every gomod; dist.version is the ctxflow distribution version, not the OCB one) and the OCB_VERSION ARG in collector/Dockerfile.
OCB_VERSION := 0.165.0
COLLECTOR_BIN := collector/build/ctxflow-collector
# Default config: text passes through, no hashing key needed; the receivers require CTXFLOW_COLLECTOR_TOKEN.
# For TLS add a second file: COLLECTOR_CONFIG="--config collector/config.gateway.yaml --config collector/config.tls.yaml".
COLLECTOR_CONFIG := --config collector/config.gateway.yaml

collector:
	GOBIN=$(CURDIR)/collector/bin go install go.opentelemetry.io/collector/cmd/builder@v$(OCB_VERSION)
	cd collector && bin/builder --config builder-config.yaml

collector-validate: collector
	CTXFLOW_CORE_ENDPOINT=https://ci.invalid CTXFLOW_API_KEY=x CTXFLOW_COLLECTOR_TOKEN=x $(COLLECTOR_BIN) validate $(COLLECTOR_CONFIG)

collector-run: collector
	@test -n "$$CTXFLOW_CORE_ENDPOINT" || { echo "CTXFLOW_CORE_ENDPOINT is empty"; exit 1; }
	@test -n "$$CTXFLOW_API_KEY" || { echo "CTXFLOW_API_KEY is empty"; exit 1; }
	@test -n "$$CTXFLOW_COLLECTOR_TOKEN" || { echo "CTXFLOW_COLLECTOR_TOKEN is empty"; exit 1; }
	$(COLLECTOR_BIN) $(COLLECTOR_CONFIG)

# Release: wheels and sdists of the published packages, in dist/ (gitignored).
RELEASE_PACKAGES := ctxflow-semconv ctxflow-otel langchain-ctxflow ctxflow-haystack
TESTPYPI_URL := https://test.pypi.org/legacy/

build:
	rm -rf dist
	for p in $(RELEASE_PACKAGES); do uv build --no-sources --package $$p --out-dir dist || exit 1; done
	uvx twine==7.0.0 check dist/*

# Needs a TestPyPI token in UV_PUBLISH_TOKEN (never committed). Publishing is one-way: a version
# can be uploaded once, so bump the version in the package pyproject before a new upload.
publish-test:
	@test -n "$$UV_PUBLISH_TOKEN" || { echo "UV_PUBLISH_TOKEN is empty"; exit 1; }
	$(MAKE) build
	uv publish --publish-url $(TESTPYPI_URL) --check-url https://test.pypi.org/simple/ dist/*

# Code quality ratchet (see README, "Code quality"). Fails if any count rises over quality-baseline.json.
quality:
	uv run python tools/quality.py check

# CI variant: also fails when the committed baseline is higher than the actual numbers.
quality-ci:
	uv run python tools/quality.py check --fail-stale

quality-update:
	uv run python tools/quality.py update

# End-to-end: real framework apps against a model stub, exporting to a real ctxflow core in Docker.
# Pulls the public core image ghcr.io/ctxflow-sh/ctxflow-core:staging; set CTXFLOW_CORE_E2E_IMAGE to use another. See e2e/README.md.
#   make e2e                       every scenario
#   make e2e-scenario S=llamaindex one scenario
e2e:
	PYTHONPATH=e2e uv run python -m ctxflow_e2e test

e2e-scenario:
	@test -n "$(S)" || { echo "S is empty: make e2e-scenario S=<scenario folder in e2e/scenarios>"; exit 1; }
	PYTHONPATH=e2e uv run python -m ctxflow_e2e test $(S)

# Keep a stack up between runs (`make e2e-scenario` then reuses it); `make e2e-down` removes it.
e2e-up:
	PYTHONPATH=e2e uv run python -m ctxflow_e2e up

e2e-down:
	PYTHONPATH=e2e uv run python -m ctxflow_e2e down
