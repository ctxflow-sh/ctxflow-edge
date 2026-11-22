"""Wire and run the `usage` worker."""

import logging
import threading

from ctxflow_edge_worker.config import UsageConfig, WorkerConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.usage.emit import UsageEmitter, init_pipeline
from ctxflow_edge_worker.usage.receiver import make_server
from ctxflow_edge_worker.usage.service import UsageService

__all__ = ["run"]

_log = logging.getLogger("ctxflow_edge_worker.usage")


def run(worker: WorkerConfig, config: UsageConfig, stop: threading.Event) -> int:
    """Serve until `stop` is set; then stop the receiver, score what is buffered, flush spans."""
    provider = init_pipeline()
    service = UsageService(config, UsageEmitter(provider.get_tracer("ctxflow.edge.usage")).emit)
    server = make_server(config, service)
    receiver = threading.Thread(target=server.serve_forever, name="otlp-receiver", daemon=True)
    sweeper = threading.Thread(
        target=service.run, args=(stop, worker.stats_interval_s), name="sweeper"
    )
    receiver.start()
    sweeper.start()
    _log.info("usage worker started", extra=log_fields(host=config.host, port=config.port))
    stop.wait()
    server.shutdown()
    server.server_close()
    sweeper.join()
    provider.shutdown()
    return 0
