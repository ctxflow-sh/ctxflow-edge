"""`ctxflow-instrument`: `opentelemetry-instrument` with the ctxflow distro and configurator."""

import os

from opentelemetry.instrumentation.auto_instrumentation import run

__all__ = ["main"]


def main() -> None:
    """Run `opentelemetry-instrument` selecting the ctxflow entry points (user values win)."""
    os.environ.setdefault("OTEL_PYTHON_DISTRO", "ctxflow")
    os.environ.setdefault("OTEL_PYTHON_CONFIGURATOR", "ctxflow")
    run()
