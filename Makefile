.PHONY: test build publish-test install lint typecheck fmt gen gen-check check validate-spike collector collector-test collector-validate collector-run quality quality-ci quality-update

install:
	uv sync --all-packages

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy

fmt:
	uv run ruff check --fix .
	uv run ruff format .

gen:
	uv run python tools/semconv_gen.py
	uv run python tools/custody_gen.py
	uv run python tools/usage_vectors_gen.py

gen-check:
	uv run python tools/semconv_gen.py --check
	uv run python tools/custody_gen.py --check
	uv run python tools/usage_vectors_gen.py --check

check: lint typecheck gen-check

# Custody tests. The collector tests reuse collector/build or build it (they skip without Go).
test:
	uv run pytest tests

# Collector version: change together in this file, collector/builder-config.yaml
# (every gomod; dist.version is the ctxflow distribution version, not the OCB one) and the OCB_VERSION ARG in collector/Dockerfile.
OCB_VERSION := 0.165.0
COLLECTOR_BIN := collector/build/ctxflow-collector
# Default config: text passes through (ADR-014), no HMAC key needed.
COLLECTOR_CONFIG := --config collector/config.gateway.yaml
# Custody config: the default plus the generated custody chain (confmap merges the two); needs CTXFLOW_HMAC_KEY.
COLLECTOR_CUSTODY_CONFIG := $(COLLECTOR_CONFIG) --config collector/generated/custody.yaml
# Add the optional content route to the local edge worker (see collector/config.worker.yaml).
COLLECTOR_WORKER_CONFIG := --config collector/config.worker.yaml
WITH_WORKER ?=
# `make collector-run CUSTODY=1` runs the custody config.
CUSTODY ?=

collector:
	GOBIN=$(CURDIR)/collector/bin go install go.opentelemetry.io/collector/cmd/builder@v$(OCB_VERSION)
	cd collector && bin/builder --config builder-config.yaml

# The usage processor (Go) against the shared conformance vectors in packages/semconv.
collector-test:
	cd collector/processors/usageprocessor && go vet ./... && go test ./...

# The default config is validated without CTXFLOW_HMAC_KEY: it must not need one.
collector-validate: collector
	env -u CTXFLOW_HMAC_KEY CTXFLOW_CORE_ENDPOINT=https://ci.invalid CTXFLOW_API_KEY=x $(COLLECTOR_BIN) validate $(COLLECTOR_CONFIG)
	env -u CTXFLOW_HMAC_KEY CTXFLOW_CORE_ENDPOINT=https://ci.invalid CTXFLOW_API_KEY=x $(COLLECTOR_BIN) validate $(COLLECTOR_CONFIG) $(COLLECTOR_WORKER_CONFIG)
	CTXFLOW_CORE_ENDPOINT=https://ci.invalid CTXFLOW_API_KEY=x CTXFLOW_HMAC_KEY=ci-validate-key-ci-validate-key-0123 $(COLLECTOR_BIN) validate $(COLLECTOR_CUSTODY_CONFIG)
	CTXFLOW_CORE_ENDPOINT=https://ci.invalid CTXFLOW_API_KEY=x CTXFLOW_HMAC_KEY=ci-validate-key-ci-validate-key-0123 $(COLLECTOR_BIN) validate $(COLLECTOR_CUSTODY_CONFIG) $(COLLECTOR_WORKER_CONFIG)

collector-run: collector
	@test -n "$$CTXFLOW_CORE_ENDPOINT" || { echo "CTXFLOW_CORE_ENDPOINT is empty"; exit 1; }
	@test -n "$$CTXFLOW_API_KEY" || { echo "CTXFLOW_API_KEY is empty"; exit 1; }
	$(if $(CUSTODY),@test -n "$$CTXFLOW_HMAC_KEY" || { echo "CTXFLOW_HMAC_KEY is empty (custody needs it)"; exit 1; })
	$(if $(WITH_WORKER),@python3 tools/check_worker_endpoint.py)
	$(COLLECTOR_BIN) $(if $(CUSTODY),$(COLLECTOR_CUSTODY_CONFIG),$(COLLECTOR_CONFIG)) $(if $(WITH_WORKER),$(COLLECTOR_WORKER_CONFIG))

validate-spike:
	uv run python tools/validate_spike.py --known-defects

# Release: wheels and sdists of the two published packages, in dist/ (gitignored).
RELEASE_PACKAGES := ctxflow-semconv ctxflow-otel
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
