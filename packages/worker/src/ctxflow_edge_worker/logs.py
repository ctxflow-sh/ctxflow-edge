"""Structured JSON logging. Messages carry counts and ids, never span content."""

import json
import logging
import sys
import time
from typing import Any

__all__ = ["configure_logging", "log_fields"]


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["error"] = record.exc_info[0].__name__ if record.exc_info[0] else "error"
        return json.dumps(entry, default=str, separators=(",", ":"))


def log_fields(**fields: object) -> dict[str, dict[str, object]]:
    """`extra=` argument that adds structured fields to a log line."""
    return {"fields": fields}


def configure_logging(level: str) -> None:
    """Send JSON log lines to stderr at `level` (replaces existing root handlers)."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
