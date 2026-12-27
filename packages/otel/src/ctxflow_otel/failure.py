"""Mark a span as failed the way the ctxflow helpers do, for the integrations that make spans."""

from ctxflow_otel._scope import error_type, record_failure

__all__ = ["error_type", "record_failure"]
