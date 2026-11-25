"""Span content extraction: moved to `ctxflow_otel.usage.extract` (shared with the SDK)."""

from ctxflow_otel.usage.extract import (
    MAX_IDENTITY_LEN,
    Doc,
    Identity,
    RawSpan,
    SpanRecord,
    extract,
)

__all__ = ["MAX_IDENTITY_LEN", "Doc", "Identity", "RawSpan", "SpanRecord", "extract"]
