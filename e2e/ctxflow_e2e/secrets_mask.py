"""Keep secrets out of the logs of a public CI run."""

from __future__ import annotations

import os


def mask(value: str) -> str:
    """Ask GitHub Actions to hide `value` in every later log line; return it unchanged."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{value}", flush=True)
    return value


def mask_image(image: str) -> str:
    """Mask an image reference and its bare repository (no `:tag`, no `@digest`); return it."""
    repository = image.split("@", 1)[0]
    name = repository.rsplit("/", 1)[-1]
    if ":" in name:
        repository = repository[: -len(name)] + name.split(":", 1)[0]
    mask(image)
    if repository != image:
        mask(repository)
    return image
