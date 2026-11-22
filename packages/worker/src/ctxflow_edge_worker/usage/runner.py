"""Run the `usage` worker."""

import logging
import threading

from ctxflow_edge_worker.config import WorkerConfig
from ctxflow_edge_worker.logs import log_fields

__all__ = ["run"]

_log = logging.getLogger("ctxflow_edge_worker.usage")


def run(worker: WorkerConfig, stop: threading.Event) -> int:
    """Idle until `stop` is set (the receiver and the evaluator arrive with the usage task)."""
    _log.info("usage worker started", extra=log_fields(log_level=worker.log_level))
    stop.wait()
    _log.info("usage worker stopped")
    return 0
