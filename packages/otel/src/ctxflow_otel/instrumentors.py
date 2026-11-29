"""AI instrumentors the SDK knows about: opt-out handling and the "installed but skipped" warning.

OpenTelemetry auto-instrumentation decides silently: an instrumentor whose declared dependencies do
not match the environment is skipped with a DEBUG line. For the AI instrumentors listed here that
silence hides missing spans, so a post-instrument hook (`warn_skipped`, the
`opentelemetry_post_instrument` entry point) names each one that is installed, whose library is
installed too, but that did not run.
"""

import logging
import os
from importlib.metadata import EntryPoint, entry_points
from importlib.util import find_spec
from typing import Final

from opentelemetry.instrumentation.environment_variables import (
    OTEL_PYTHON_DISABLED_INSTRUMENTATIONS,
)
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

from ctxflow_otel.mcp import native_propagation

__all__ = ["KNOWN_AI_INSTRUMENTORS", "is_disabled", "library_installed", "warn_skipped"]

_log = logging.getLogger(__name__)
_GROUP: Final = "opentelemetry_instrumentor"
_DEFAULT_HINT: Final = (
    "OpenTelemetry skips an instrumentor whose declared dependencies do not match the installed "
    "libraries (OTEL_LOG_LEVEL=debug shows which): fix that dependency"
)
_HINTS: Final = {
    "llama_index": (
        "ctxflow activates it itself, so check that it imports: pip install -U "
        '"ctxflow-otel[llamaindex]" and run with OTEL_LOG_LEVEL=debug'
    ),
}

# OpenInference instrumentor distribution -> module of the library it instruments.
KNOWN_AI_INSTRUMENTORS: Final[dict[str, str]] = {
    "openinference-instrumentation-llama-index": "llama_index.core",
    "openinference-instrumentation-mcp": "mcp",
    "openinference-instrumentation-openai": "openai",
    "openinference-instrumentation-anthropic": "anthropic",
    "openinference-instrumentation-langchain": "langchain_core",
}


def is_disabled(name: str) -> bool:
    """True if `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` names `name` or holds the `*` wildcard."""
    raw = os.environ.get(OTEL_PYTHON_DISABLED_INSTRUMENTATIONS, "")
    disabled = {part.strip() for part in raw.split(",")}
    return name in disabled or "*" in disabled


def library_installed(module: str) -> bool:
    """True if `module` can be imported (checked without importing it)."""
    try:
        return find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _skipped(entry_point: EntryPoint, library: str) -> bool:
    """True if the instrumentor of `entry_point` should be running and is not."""
    if is_disabled(entry_point.name) or not library_installed(library):
        return False
    if entry_point.name == "mcp" and native_propagation():
        return False  # MCP 2.x propagates natively: the distro skips this one on purpose
    try:
        instrumentor = entry_point.load()
    except Exception:  # an instrumentor that does not even import did not run
        return True
    if not (isinstance(instrumentor, type) and issubclass(instrumentor, BaseInstrumentor)):
        return False
    return not instrumentor().is_instrumented_by_opentelemetry


def warn_skipped() -> None:
    """Log at WARNING each known AI instrumentor that is installed but did not run.

    Runs after OpenTelemetry has loaded the instrumentors (`opentelemetry_post_instrument`).
    """
    for entry_point in entry_points(group=_GROUP):
        dist = entry_point.dist
        library = KNOWN_AI_INSTRUMENTORS.get(dist.name) if dist is not None else None
        if dist is None or library is None or not _skipped(entry_point, library):
            continue
        _log.warning(
            "%s is installed but was not activated, so its spans are missing: %s. Or set "
            "OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=%s to silence this warning",
            dist.name,
            _HINTS.get(entry_point.name, _DEFAULT_HINT),
            entry_point.name,
        )
