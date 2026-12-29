"""Auto-instrumentation: the ctxflow distro and configurator for `opentelemetry-instrument`.

`init()` and `ctxflow-instrument` share one code path, `CtxflowConfigurator`. It subclasses
`_OTelSDKConfigurator`, which is private by name but is the extension point that upstream
documents for distros ("distros should subclass this configurator").
"""

import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib.metadata import EntryPoint
from typing import Final

from ctxflow_semconv import RESOURCE_SEMCONV_VERSION
from opentelemetry import trace
from opentelemetry.instrumentation.distro import BaseDistro
from opentelemetry.sdk._configuration import _OTelSDKConfigurator
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter

from ctxflow_otel._version import dist_version
from ctxflow_otel.config import Config, ignored_custody_variables, ignored_usage_variables
from ctxflow_otel.export import ItemIdentityExporter
from ctxflow_otel.identity import IdentityProcessor
from ctxflow_otel.instrumentors import library_installed
from ctxflow_otel.langchain import RootRunProcessor
from ctxflow_otel.mcp import instrument_mcp, native_propagation

__all__ = [
    "DISTRO_NAME",
    "CtxflowConfigurator",
    "CtxflowDistro",
    "apply_env_defaults",
    "configure_sdk",
    "export_processor_factory",
    "installed",
    "use_synchronous_export",
    "warn_ignored_custody",
    "warn_ignored_usage",
]

DISTRO_NAME: Final = "ctxflow-otel"
_HAYSTACK_PACKAGE: Final = "haystack_integrations.components.connectors.ctxflow"  # ctxflow-haystack

# Local constant: the SDK exports `OTEL_CONFIG_FILE` only from 1.43, and before that it does not
# read the variable at all.
_OTEL_CONFIG_FILE: Final = "OTEL_CONFIG_FILE"

_log = logging.getLogger(__name__)
_state_lock = threading.Lock()
_installed: tuple[TracerProvider, Config] | None = None
_custody_warned = threading.Event()
_usage_warned = threading.Event()
_synchronous_export = threading.Event()

# Only traces are shipped for now: metrics and logs exporters stay off unless the user sets them.
# The exporter is `otlp_proto_http` (the only OTLP exporter in our dependencies).
_ENV_DEFAULTS: Final[dict[str, str]] = {
    "OTEL_TRACES_EXPORTER": "otlp_proto_http",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
}


# The user's span attribute count limit. Either one set wins over the ctxflow default (none).
_SPAN_ATTRIBUTE_LIMIT: Final = "OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT"
_ATTRIBUTE_LIMIT: Final = "OTEL_ATTRIBUTE_COUNT_LIMIT"


@contextmanager
def _unlimited_span_attributes() -> Iterator[None]:
    """No span attribute count limit (the OpenTelemetry default is 128) for a provider built in
    the block, unless the user set one.

    The variable is set only inside the block, so child processes and other providers keep theirs.
    An empty value is how the OpenTelemetry SDK spells "no limit".
    """
    if any(os.environ.get(n, "").strip() for n in (_SPAN_ATTRIBUTE_LIMIT, _ATTRIBUTE_LIMIT)):
        yield
        return
    before = os.environ.get(_SPAN_ATTRIBUTE_LIMIT)
    os.environ[_SPAN_ATTRIBUTE_LIMIT] = ""
    try:
        yield
    finally:
        if before is None:
            del os.environ[_SPAN_ATTRIBUTE_LIMIT]
        else:
            os.environ[_SPAN_ATTRIBUTE_LIMIT] = before


def apply_env_defaults() -> None:
    """Set the ctxflow defaults for the `OTEL_*` exporter variables; user values win.

    The defaults are written to `os.environ`, so child processes inherit them.
    """
    for key, value in _ENV_DEFAULTS.items():
        os.environ.setdefault(key, value)


def installed() -> tuple[TracerProvider, Config] | None:
    """The provider and config installed by `CtxflowConfigurator` in this process, if any."""
    with _state_lock:
        return _installed


def configure_sdk(config: Config) -> None:
    """Install the ctxflow pipeline with `config` (what `init()` calls)."""
    CtxflowConfigurator().configure(ctxflow_config=config)


def warn_ignored_custody() -> None:
    """Warn once per process if `CTXFLOW_CUSTODY` or `CTXFLOW_HMAC_KEY` is still set."""
    names = ignored_custody_variables()
    if not names or _custody_warned.is_set():
        return
    _custody_warned.set()
    _log.warning(
        "%s ignored (no custody; use self-hosting)",
        " and ".join(names),
    )


def warn_ignored_usage() -> None:
    """Warn once per process if a removed `CTXFLOW_USAGE*` variable is still set."""
    names = ignored_usage_variables()
    if not names or _usage_warned.is_set():
        return
    _usage_warned.set()
    _log.warning(
        "%s ignored: they have no effect since 0.2.2 (no usage judgement)", ", ".join(names)
    )


def use_synchronous_export() -> None:
    """Export each span when it ends in the next SDK built here (for workers a pool may kill)."""
    _synchronous_export.set()


def export_processor_factory() -> Callable[[SpanExporter], SpanProcessor]:
    """Build the `export_span_processor` factory: a batch processor over `ItemIdentityExporter`
    (a simple one if `use_synchronous_export()` was called)."""

    def factory(exporter: SpanExporter) -> SpanProcessor:
        if _synchronous_export.is_set():
            return SimpleSpanProcessor(ItemIdentityExporter(exporter))
        return BatchSpanProcessor(ItemIdentityExporter(exporter))

    return factory


class CtxflowConfigurator(_OTelSDKConfigurator):
    """SDK configurator that adds identity and wraps every span exporter with the item identity."""

    def _configure(self, **kwargs: object) -> None:
        if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
            return
        if os.environ.get(_OTEL_CONFIG_FILE):
            raise RuntimeError(
                f"{_OTEL_CONFIG_FILE} is set, but declarative configuration ignores the ctxflow "
                "processors, so spans would leave without identity. Unset it, or build "
                "your own TracerProvider and call ctxflow_otel.attach(provider)."
            )
        apply_env_defaults()
        if native_propagation():
            instrument_mcp()  # the MCP SDK propagates; this adds the baggage (see ctxflow_otel.mcp)
        explicit = kwargs.pop("ctxflow_config", None)  # passed by `configure_sdk`
        if explicit is not None and not isinstance(explicit, Config):
            raise TypeError(f"ctxflow_config must be a Config, got {type(explicit).__name__}")
        config = explicit or Config.from_env()
        warn_ignored_custody()
        warn_ignored_usage()
        propagators = os.environ.get("OTEL_PROPAGATORS")
        if propagators is not None and "baggage" not in {
            p.strip().lower() for p in propagators.split(",")
        }:
            _log.warning(
                "OTEL_PROPAGATORS=%s has no `baggage`: conversation identity will not cross "
                "service boundaries",
                propagators,
            )
        kwargs.setdefault("resource_attributes", {})
        resource_attributes = kwargs["resource_attributes"]
        if isinstance(resource_attributes, dict):
            resource_attributes.setdefault("telemetry.distro.name", DISTRO_NAME)
            resource_attributes.setdefault("telemetry.distro.version", dist_version(DISTRO_NAME))
            resource_attributes.setdefault(
                RESOURCE_SEMCONV_VERSION, dist_version("ctxflow-semconv")
            )
        # These first, so the exporter processors see their attributes.
        kwargs["span_processors"] = [IdentityProcessor(), RootRunProcessor()]
        kwargs["export_span_processor"] = export_processor_factory()
        with _unlimited_span_attributes():
            super()._configure(**kwargs)
        provider = trace.get_tracer_provider()
        if isinstance(provider, TracerProvider):
            global _installed
            with _state_lock:
                _installed = (provider, config)


class CtxflowDistro(BaseDistro):
    """Distro: exporter defaults for `opentelemetry-instrument` (the configurator does the rest)."""

    def load_instrumentor(self, entry_point: EntryPoint, **kwargs: object) -> None:
        """Skip the openinference MCP instrumentation when the SDK propagates natively (2.x), the
        stock LlamaIndex one (ctxflow activates it with its own `TraceConfig`) and, when
        `ctxflow-haystack` is installed, the other Haystack ones (every span would be double)."""
        if entry_point.name == "mcp" and native_propagation():
            _log.debug("MCP SDK 2.x propagates natively: not loading %s", entry_point.value)
            return
        if entry_point.name == "llama_index" and not entry_point.value.startswith("ctxflow_otel."):
            _log.debug("ctxflow activates LlamaIndex itself: not loading %s", entry_point.value)
            return
        if (
            entry_point.name == "haystack"
            and not entry_point.value.startswith(_HAYSTACK_PACKAGE)
            and library_installed(_HAYSTACK_PACKAGE)
        ):
            _log.debug("ctxflow-haystack traces Haystack: not loading %s", entry_point.value)
            return
        super().load_instrumentor(entry_point, **kwargs)

    def _configure(self, **kwargs: object) -> None:
        apply_env_defaults()
