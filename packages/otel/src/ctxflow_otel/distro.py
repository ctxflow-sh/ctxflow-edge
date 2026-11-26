"""Auto-instrumentation: the ctxflow distro and configurator for `opentelemetry-instrument`.

`init()` and `ctxflow-instrument` share one code path, `CtxflowConfigurator`. It subclasses
`_OTelSDKConfigurator`, which is private by name but is the extension point that upstream
documents for distros ("distros should subclass this configurator").
"""

import logging
import os
import threading
from collections.abc import Callable
from importlib.metadata import version
from typing import Final

from ctxflow_semconv import CustodyMode
from opentelemetry import trace
from opentelemetry.instrumentation.distro import BaseDistro
from opentelemetry.sdk._configuration import _OTelSDKConfigurator
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from ctxflow_otel.config import Config
from ctxflow_otel.custody import CustodySpanExporter
from ctxflow_otel.export import TextSpanExporter
from ctxflow_otel.guard import keep_custody
from ctxflow_otel.identity import IdentityProcessor
from ctxflow_otel.usage.processor import UsageProcessor

__all__ = [
    "DISTRO_NAME",
    "CtxflowConfigurator",
    "CtxflowDistro",
    "apply_env_defaults",
    "configure_sdk",
    "custody_processor_factory",
    "export_mode",
    "installed",
    "usage_processors",
    "warn_missing_key",
]

DISTRO_NAME: Final = "ctxflow-otel"

# Local constant: the SDK exports `OTEL_CONFIG_FILE` only from 1.43, and before that it does not
# read the variable at all.
_OTEL_CONFIG_FILE: Final = "OTEL_CONFIG_FILE"

_log = logging.getLogger(__name__)
_state_lock = threading.Lock()
_installed: tuple[TracerProvider, Config] | None = None
_key_warned = threading.Event()

# What custody without `CTXFLOW_HMAC_KEY` loses, per mode (ADR-014: the key is required only there).
_MISSING_KEY: Final[dict[CustodyMode, str]] = {
    CustodyMode.ON: (
        "no chunk ids, text or source hashes and no usage span leave this process: retrieved "
        "items are not verifiable and there is no lineage or usage per chunk"
    ),
    CustodyMode.COLLECTOR: (
        "this process exports no keyed chunk ids or hashes (ingestion emits no "
        "`ctxflow.chunks.ids`); your collector's custody config keys the rest with its own key"
    ),
}

# Only traces are shipped for now: metrics and logs exporters stay off unless the user sets them.
# The exporter is `otlp_proto_http` (the only OTLP exporter in our dependencies).
_ENV_DEFAULTS: Final[dict[str, str]] = {
    "OTEL_TRACES_EXPORTER": "otlp_proto_http",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
}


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


def warn_missing_key(config: Config) -> None:
    """Warn once per process when custody is `on` or `collector` and `CTXFLOW_HMAC_KEY` is not set.

    With `off` (the default) the key is optional and nothing is logged.
    """
    lost = _MISSING_KEY.get(config.custody)
    if lost is None or config.hmac_key or _key_warned.is_set():
        return
    _key_warned.set()
    _log.warning(
        "CTXFLOW_CUSTODY=%s without CTXFLOW_HMAC_KEY: %s. Set CTXFLOW_HMAC_KEY (`openssl rand -hex "
        "32`, the same key in ingestion, agent and collector), or use CTXFLOW_CUSTODY=off",
        config.custody.value,
        lost,
    )


def usage_processors(config: Config, provider: TracerProvider | None = None) -> list[SpanProcessor]:
    """The usage processor, or none if usage is off or custody is `collector` (it scores there)."""
    if not config.usage or config.custody is CustodyMode.COLLECTOR:
        return []
    hashing = config.hashing()
    return [
        UsageProcessor(
            config.usage_threshold,
            provider,
            config.usage_retrieval_tools,
            hashing.key,
            custody=hashing.custody,
        )
    ]


def export_mode(config: Config, exporter: SpanExporter) -> CustodyMode:
    """The custody mode applied to `exporter`: the configured one, but `on` when `collector` is
    configured and the exporter sends to ctxflow itself (see `guard.keep_custody`).
    """
    if config.custody is CustodyMode.COLLECTOR and keep_custody(exporter):
        return CustodyMode.ON
    return config.custody


def custody_processor_factory(config: Config) -> Callable[[SpanExporter], SpanProcessor]:
    """Build the `export_span_processor` factory: a batch processor over the mode's exporter.

    `on`: `CustodySpanExporter` (content removed, ADR-006). `off` and `collector`:
    `TextSpanExporter` (content leaves; with `off` the retrieval spans get their item identity).
    Every exporter declares the mode it applied on the resource (`ctxflow.custody.mode`).
    """

    def factory(exporter: SpanExporter) -> SpanProcessor:
        mode = export_mode(config, exporter)
        key = config.hashing().key
        if mode is CustodyMode.ON:
            return BatchSpanProcessor(CustodySpanExporter(exporter, key))
        return BatchSpanProcessor(TextSpanExporter(exporter, mode, key))

    return factory


class CtxflowConfigurator(_OTelSDKConfigurator):
    """SDK configurator that adds identity and wraps every span exporter with the custody."""

    def _configure(self, **kwargs: object) -> None:
        if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
            return
        if os.environ.get(_OTEL_CONFIG_FILE):
            raise RuntimeError(
                f"{_OTEL_CONFIG_FILE} is set, but declarative configuration ignores the ctxflow "
                "processors, so spans would leave without custody. Unset it, or build your "
                "own TracerProvider and call ctxflow_otel.attach(provider)."
            )
        apply_env_defaults()
        explicit = kwargs.pop("ctxflow_config", None)  # passed by `configure_sdk`
        if explicit is not None and not isinstance(explicit, Config):
            raise TypeError(f"ctxflow_config must be a Config, got {type(explicit).__name__}")
        config = explicit or Config.from_env()
        warn_missing_key(config)
        propagators = os.environ.get("OTEL_PROPAGATORS")
        if propagators is not None and "baggage" not in {
            p.strip().lower() for p in propagators.split(",")
        }:
            _log.warning(
                "OTEL_PROPAGATORS=%s has no `baggage`: conversation identity will not cross "
                "service boundaries",
                propagators,
            )
        for signal in ("METRICS", "LOGS"):
            name = f"OTEL_{signal}_EXPORTER"
            if os.environ.get(name, "none").strip().lower() != "none":
                _log.warning(
                    "%s=%s: ctxflow custody (CTXFLOW_CUSTODY=on) covers traces only; "
                    "this signal is never redacted",
                    name,
                    os.environ[name],
                )
        kwargs.setdefault("resource_attributes", {})
        resource_attributes = kwargs["resource_attributes"]
        if isinstance(resource_attributes, dict):
            resource_attributes.setdefault("telemetry.distro.name", DISTRO_NAME)
            resource_attributes.setdefault("telemetry.distro.version", version(DISTRO_NAME))
        # Identity first, so the exporter processors see its attributes.
        kwargs["span_processors"] = [IdentityProcessor(), *usage_processors(config)]
        kwargs["export_span_processor"] = custody_processor_factory(config)
        super()._configure(**kwargs)
        provider = trace.get_tracer_provider()
        if isinstance(provider, TracerProvider):
            global _installed
            with _state_lock:
                _installed = (provider, config)


class CtxflowDistro(BaseDistro):
    """Distro: exporter defaults for `opentelemetry-instrument` (the configurator does the rest)."""

    def _configure(self, **kwargs: object) -> None:
        apply_env_defaults()
