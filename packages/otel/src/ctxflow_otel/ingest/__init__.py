"""Ingestion extras: C1 chunk metadata, `ingest.*` spans and optional deterministic chunk ids (C2).

`instrument_ingest()` enables every extra whose library is installed (`ctxflow-otel[llamaindex]`).
The shared helpers are in `ctxflow_otel.ingest.common`.
"""

import logging

from ctxflow_otel.config import Config

__all__ = ["instrument_ingest"]

_log = logging.getLogger(__name__)


def instrument_ingest(config: Config | None = None) -> list[str]:
    """Enable the ingestion extras whose library is installed. Idempotent.

    Returns the names of the extras that are enabled (empty if none is installed). `init()` calls
    this; `ctxflow-instrument` gets the same instrumentors through their entry points. `attach()`
    does not: call this yourself if you own the provider. Chunk ids are deterministic if
    `config.deterministic_ids` (env `CTXFLOW_DETERMINISTIC_IDS`) is on.
    """
    cfg = config or Config.from_env()
    enabled: list[str] = []
    try:
        from ctxflow_otel.ingest.llamaindex import LlamaIndexIngestInstrumentor
    except ImportError:
        pass
    else:
        instrumentor = LlamaIndexIngestInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument(config=cfg)
        enabled.append("llamaindex")
    return enabled
