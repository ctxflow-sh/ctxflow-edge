.PHONY: install lint typecheck fmt gen gen-check check collector collector-run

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

OCB_VERSION := 0.165.0
COLLECTOR_BIN := collector/build/ctxflow-collector

collector:
	GOBIN=$(CURDIR)/collector/bin go install go.opentelemetry.io/collector/cmd/builder@v$(OCB_VERSION)
	cd collector && bin/builder --config builder-config.yaml

collector-run: collector
	$(COLLECTOR_BIN) --config collector/config.gateway.yaml
