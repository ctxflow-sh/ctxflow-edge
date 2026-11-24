"""Wire and run the `usage` worker."""

import logging
import threading

from ctxflow_edge_worker.config import ConfigError, UsageConfig, WorkerConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.usage.emit import UsageEmitter, init_pipeline
from ctxflow_edge_worker.usage.receiver import make_server
from ctxflow_edge_worker.usage.service import UsageService

__all__ = ["run"]

_log = logging.getLogger("ctxflow_edge_worker.usage")


def run(worker: WorkerConfig, config: UsageConfig, stop: threading.Event) -> int:
    """Serve until `stop` is set, then drain requests, score what is buffered, flush spans.

    Raises `ConfigError` if the SDK pipeline or the receiver socket cannot start.
    """
    try:
        provider = init_pipeline()
        emitter = UsageEmitter(provider.get_tracer("ctxflow.edge.usage"))
        service = UsageService(config, emitter.emit, emitter.emit_not_evaluated)
        server = make_server(config, service)
    except OSError as exc:
        raise ConfigError(f"cannot listen on {config.host}:{config.port}: {exc.strerror}") from exc
    except Exception as exc:
        raise ConfigError(f"cannot start the SDK pipeline: {type(exc).__name__}") from exc
    sweeper_stop = threading.Event()
    receiver = threading.Thread(target=server.serve_forever, name="otlp-receiver", daemon=True)
    sweeper = threading.Thread(
        target=service.run, args=(sweeper_stop, worker.stats_interval_s), name="sweeper"
    )
    receiver.start()
    sweeper.start()
    _log.info("usage worker started", extra=log_fields(host=config.host, port=config.port))
    stop.wait()
    server.shutdown()
    server.server_close()  # joins the in-flight request threads
    sweeper_stop.set()  # only now: the final flush sees every accepted span
    sweeper.join()
    provider.shutdown()
    return 0
