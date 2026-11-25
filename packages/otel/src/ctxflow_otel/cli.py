"""`ctxflow-instrument`: `opentelemetry-instrument` with the ctxflow distro and configurator."""

import logging
import os

from opentelemetry.instrumentation.auto_instrumentation import run

__all__ = ["main"]

_log = logging.getLogger(__name__)


def main() -> None:
    """Run `opentelemetry-instrument` selecting the ctxflow entry points (user values win).

    If the user points either variable elsewhere, the ctxflow pipeline (custody mode, identity,
    usage) is not installed: warn loudly.
    """
    for name in ("OTEL_PYTHON_DISTRO", "OTEL_PYTHON_CONFIGURATOR"):
        value = os.environ.setdefault(name, "ctxflow")
        if value != "ctxflow":
            _log.warning(
                "%s=%s: the ctxflow configurator is not selected, so spans leave WITHOUT the "
                "ctxflow pipeline (CTXFLOW_CUSTODY is not applied)",
                name,
                value,
            )
    run()
