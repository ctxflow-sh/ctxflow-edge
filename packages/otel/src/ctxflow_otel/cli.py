"""Console scripts: `ctxflow-instrument` (`opentelemetry-instrument` with the ctxflow distro and
configurator) and `ctxflow-otel` (`ctxflow-otel check`)."""

import argparse
import logging
import os
import sys

from opentelemetry.instrumentation.auto_instrumentation import run

from ctxflow_otel.check import run_check

__all__ = ["main", "otel_main"]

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


def otel_main(argv: list[str] | None = None) -> None:
    """`ctxflow-otel <command>` (also `python -m ctxflow_otel <command>`). Commands: `check`."""
    parser = argparse.ArgumentParser(prog="ctxflow-otel", description="ctxflow OpenTelemetry SDK")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "check",
        help="check the config, the custody key, the exporter endpoint and the core API key",
        description="Exit code 0 if every check passed, 1 otherwise. See the ctxflow-otel README.",
    )
    parser.parse_args(argv)
    try:
        code = run_check()
    except Exception as exc:  # last line of defence: never a traceback, it can echo a secret
        print(f"FAIL: internal error ({type(exc).__name__})")
        code = 1
    sys.exit(code)
