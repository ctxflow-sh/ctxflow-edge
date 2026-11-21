"""Auto-instrumentation: the ctxflow distro and configurator for `opentelemetry-instrument`.

`init()` and `ctxflow-instrument` share one code path, `CtxflowConfigurator`. It subclasses
`_OTelSDKConfigurator`, which is private by name but is the extension point that upstream
documents for distros ("distros should subclass this configurator").
"""

import os
from collections.abc import Callable
from importlib.metadata import version
from typing import Final

from opentelemetry.instrumentation.distro import BaseDistro
from opentelemetry.sdk._configuration import _OTelSDKConfigurator
from opentelemetry.sdk.environment_variables import OTEL_CONFIG_FILE
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from ctxflow_otel.config import Config
from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_otel.identity import IdentityProcessor

__all__ = [
    "DISTRO_NAME",
    "CtxflowConfigurator",
    "CtxflowDistro",
    "apply_env_defaults",
    "custody_processor_factory",
]

DISTRO_NAME: Final = "ctxflow-otel"

# Only traces are shipped for now: metrics and logs exporters stay off unless the user sets them.
# The exporter is `otlp_proto_http` (the only OTLP exporter in our dependencies).
_ENV_DEFAULTS: Final[dict[str, str]] = {
    "OTEL_TRACES_EXPORTER": "otlp_proto_http",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
}


def apply_env_defaults() -> None:
    """Set the ctxflow defaults for the `OTEL_*` exporter variables; user values win."""
    for key, value in _ENV_DEFAULTS.items():
        os.environ.setdefault(key, value)


def custody_processor_factory(config: Config) -> Callable[[SpanExporter], SpanProcessor]:
    """Build the `export_span_processor` factory: a batch processor over the custody exporter.

    With custody off it is a plain `BatchSpanProcessor`.
    """

    def factory(exporter: SpanExporter) -> SpanProcessor:
        if config.custody:
            key = config.hmac_key.encode("utf-8") if config.hmac_key else None
            exporter = CustodySpanExporter(exporter, key)
        return BatchSpanProcessor(exporter)

    return factory


class CtxflowConfigurator(_OTelSDKConfigurator):
    """SDK configurator that adds identity and wraps every span exporter with the custody."""

    def _configure(self, **kwargs: object) -> None:
        if os.environ.get(OTEL_CONFIG_FILE):
            raise RuntimeError(
                f"{OTEL_CONFIG_FILE} is set, but declarative configuration ignores the ctxflow "
                "processors, so spans would leave without custody. Unset it, or build your "
                "own TracerProvider and call ctxflow_otel.attach(provider)."
            )
        apply_env_defaults()
        explicit = kwargs.pop("ctxflow_config", None)  # passed by `init(config)`
        config = explicit if isinstance(explicit, Config) else Config.from_env()
        kwargs.setdefault("resource_attributes", {})
        resource_attributes = kwargs["resource_attributes"]
        if isinstance(resource_attributes, dict):
            resource_attributes.setdefault("telemetry.distro.name", DISTRO_NAME)
            resource_attributes.setdefault("telemetry.distro.version", version(DISTRO_NAME))
        # Identity first, so the exporter processors see its attributes.
        kwargs["span_processors"] = [IdentityProcessor()]
        kwargs["export_span_processor"] = custody_processor_factory(config)
        super()._configure(**kwargs)


class CtxflowDistro(BaseDistro):
    """Distro: exporter defaults for `opentelemetry-instrument` (the configurator does the rest)."""

    def _configure(self, **kwargs: object) -> None:
        apply_env_defaults()
