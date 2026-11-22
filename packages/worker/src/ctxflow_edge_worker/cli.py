"""`ctxflow-edge-worker` command line: one subcommand per worker role."""

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Sequence
from types import FrameType

from ctxflow_edge_worker.config import ConfigError, UsageConfig, WorkerConfig
from ctxflow_edge_worker.logs import configure_logging, log_fields
from ctxflow_edge_worker.usage import runner

__all__ = ["main"]

_log = logging.getLogger("ctxflow_edge_worker")


def _wait_for_signal() -> threading.Event:
    """Event that is set on SIGINT or SIGTERM."""
    stop = threading.Event()

    def handler(signum: int, _frame: FrameType | None) -> None:
        _log.info("shutdown requested", extra=log_fields(signal=signal.Signals(signum).name))
        stop.set()

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)
    return stop


def _run_usage(worker: WorkerConfig) -> int:
    """Run the usage worker until a signal arrives, then flush and exit."""
    return runner.run(worker, UsageConfig.from_env(), _wait_for_signal())


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of `ctxflow-edge-worker`. Returns the process exit code."""
    parser = argparse.ArgumentParser(
        prog="ctxflow-edge-worker",
        description="ctxflow edge worker. Configuration comes from CTXFLOW_WORKER_* variables.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("usage", help="score whether answers use the context items they retrieved")
    parser.parse_args(argv)  # one subcommand today: `usage`
    try:
        worker = WorkerConfig.from_env()
        configure_logging(worker.log_level)
        return _run_usage(worker)
    except ConfigError as exc:
        print(f"ctxflow-edge-worker: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
