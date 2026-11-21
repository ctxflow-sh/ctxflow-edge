.PHONY: install lint typecheck fmt gen gen-check check validate-spike collector collector-validate collector-run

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

gen-check:
	uv run python tools/semconv_gen.py --check

check: lint typecheck gen-check

# Collector version: change together in this file, collector/builder-config.yaml
# (dist.version and every gomod) and the OCB_VERSION ARG in collector/Dockerfile.
OCB_VERSION := 0.165.0
COLLECTOR_BIN := collector/build/ctxflow-collector

collector:
	GOBIN=$(CURDIR)/collector/bin go install go.opentelemetry.io/collector/cmd/builder@v$(OCB_VERSION)
	cd collector && bin/builder --config builder-config.yaml

collector-validate: collector
	CTXFLOW_CORE_ENDPOINT=https://ci.invalid CTXFLOW_API_KEY=x $(COLLECTOR_BIN) validate --config collector/config.gateway.yaml

collector-run: collector
	@test -n "$$CTXFLOW_CORE_ENDPOINT" || { echo "CTXFLOW_CORE_ENDPOINT is empty"; exit 1; }
	@test -n "$$CTXFLOW_API_KEY" || { echo "CTXFLOW_API_KEY is empty"; exit 1; }
	$(COLLECTOR_BIN) --config collector/config.gateway.yaml

validate-spike:
	uv run python tools/validate_spike.py --known-defects
