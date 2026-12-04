"""Installed version of a distribution, read once."""

from functools import cache
from importlib.metadata import version


@cache
def dist_version(name: str) -> str:
    """The installed version of the distribution `name` (cached: the lookup reads the disk)."""
    return version(name)
