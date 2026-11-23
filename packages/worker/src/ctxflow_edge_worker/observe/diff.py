"""Compare two snapshots of an observed system (`diff_snapshots` of the spike)."""

from collections.abc import Mapping
from dataclasses import dataclass

from ctxflow_semconv import IndexOp

__all__ = ["Change", "diff_snapshots"]


@dataclass(frozen=True, slots=True)
class Change:
    """One key that was added, removed or changed between two snapshots."""

    key: str
    op: IndexOp


def diff_snapshots(prev: Mapping[str, str], curr: Mapping[str, str]) -> list[Change]:
    """Compare two `{key: fingerprint}` snapshots; the result is sorted by key."""
    changes = [Change(key, IndexOp.INSERT) for key in curr.keys() - prev.keys()]
    changes += [Change(key, IndexOp.DELETE) for key in prev.keys() - curr.keys()]
    changes += [
        Change(key, IndexOp.UPDATE) for key in curr.keys() & prev.keys() if curr[key] != prev[key]
    ]
    return sorted(changes, key=lambda change: change.key)
