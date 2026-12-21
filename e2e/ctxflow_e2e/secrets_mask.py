"""Keep secrets out of the logs of a public CI run."""

from __future__ import annotations

import os


def mask(value: str) -> str:
    """Ask GitHub Actions to hide `value` in every later log line; return it unchanged."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{value}", flush=True)
    return value
