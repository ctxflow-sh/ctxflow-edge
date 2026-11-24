"""`ctxflow-edge-worker` command line: one subcommand per worker role."""

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Sequence
from types import FrameType

from ctxflow_edge_worker.check import run_check
from ctxflow_edge_worker.config import ConfigError, ObserveConfig, UsageConfig, WorkerConfig
from ctxflow_edge_worker.logs import configure_logging, log_fields
from ctxflow_edge_worker.observe import runner as observe_runner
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


def _run_observe_index(worker: WorkerConfig, once: bool) -> int:
    """Poll the observed indexes until a signal arrives (or once), then flush and exit."""
    return observe_runner.run_index(worker, ObserveConfig.from_env(), _wait_for_signal(), once)


def _run_observe_source(worker: WorkerConfig, once: bool) -> int:
    """Poll the observed sources until a signal arrives (or once), then flush and exit."""
    return observe_runner.run_source(worker, ObserveConfig.from_env(), _wait_for_signal(), once)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of `ctxflow-edge-worker`. Returns the process exit code."""
    parser = argparse.ArgumentParser(
        prog="ctxflow-edge-worker",
        description="ctxflow edge worker. Configuration comes from CTXFLOW_WORKER_* variables.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "check",
        help="exit 0 when the core answers and accepts CTXFLOW_API_KEY (compose healthcheck)",
    )
    sub.add_parser("usage", help="score whether answers use the context items they retrieved")
    observe = sub.add_parser(
        "observe", help="observe the customer's index and sources (no content)"
    )
    observe_sub = observe.add_subparsers(dest="target", required=True)
    index = observe_sub.add_parser("index", help="poll an index table and emit index.change spans")
    index.add_argument("--once", action="store_true", help="poll once and exit")
    index.add_argument(
        "--print-view",
        action="store_true",
        help="print the SQL of the view each adapter needs (for the customer to review) and exit",
    )
    index.add_argument("--adapter", help="with --print-view: only the adapter of this name")
    source = observe_sub.add_parser(
        "source", help="poll a directory or S3 bucket of documents and emit source.version spans"
    )
    source.add_argument("--once", action="store_true", help="poll once and exit")
    args = parser.parse_args(argv)
    try:
        if str(args.command) == "check":
            return run_check()
        worker = WorkerConfig.from_env()
        configure_logging(worker.log_level)
        if str(args.command) == "observe" and str(args.target) == "source":
            return _run_observe_source(worker, bool(args.once))
        if str(args.command) == "observe" and bool(args.print_view):
            return observe_runner.print_views(
                ObserveConfig.from_env(), None if args.adapter is None else str(args.adapter)
            )
        if str(args.command) == "observe":
            return _run_observe_index(worker, bool(args.once))
        return _run_usage(worker)
    except ConfigError as exc:
        print(f"ctxflow-edge-worker: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
