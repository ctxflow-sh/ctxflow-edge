.PHONY: install lint typecheck fmt gen gen-check check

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
