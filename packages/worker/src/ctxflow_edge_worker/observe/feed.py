"""Where the observers get their adapters: a local directory (fixed) or the control plane (live).

A feed is asked for the current adapter set once per loop turn. `ControlFeed` polls the control
plane on its own clock, applies only adapters that verify, keeps the previous version of any that
does not, drops those the control plane no longer lists (their state stays), and persists the last
good set in the state file so a restart with the control plane down still runs it.
"""

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol

from ctxflow_edge_worker.config import ConfigError, ObserveConfig
from ctxflow_edge_worker.logs import log_fields
from ctxflow_edge_worker.observe.adapter import Adapter, SourceAdapter
from ctxflow_edge_worker.observe.control import (
    ControlClient,
    FetchError,
    Pinned,
    load_pinned_key,
    verify_entry,
)
from ctxflow_edge_worker.observe.state import StateStore

__all__ = ["ControlFeed", "DirFeed", "Feed", "Kind"]

type Kind = Literal["index", "source"]
_log = logging.getLogger("ctxflow_edge_worker.observe")
_NEVER: Final = float("inf")


class Feed(Protocol):
    """A source of adapters of one kind."""

    @property
    def kind(self) -> Kind:
        """Which observer this feed serves."""
        ...

    @property
    def next_due(self) -> float:
        """Monotonic time at which `refresh` has work to do (`inf` if never)."""
        ...

    def refresh(self) -> Sequence[Adapter | SourceAdapter]:
        """Update from the source when due and return the current adapters."""
        ...


class DirFeed:
    """Adapters of a local directory (no signature), reloaded when a file changes.

    Each `refresh` (once per loop turn) compares the (name, mtime, size) of the `*.yaml` / `*.yml`
    files with the last load and, if they differ, loads the directory again. A directory that no
    longer loads (bad file, no adapter of this kind, unconfigured connection) keeps the
    adapters that were running and is tried again at the next refresh.
    """

    next_due = _NEVER

    def __init__(
        self,
        kind: Kind,
        directory: Path,
        load: Callable[[Path], Sequence[Adapter | SourceAdapter]],
    ) -> None:
        """Load the adapters of `kind` once (errors propagate: the worker does not start)."""
        self.kind: Kind = kind
        self._directory = directory
        self._load = load
        self._signature = _signature(directory)
        self._adapters = load(directory)

    def refresh(self) -> Sequence[Adapter | SourceAdapter]:
        """The current adapters; reloaded if a file of the directory changed."""
        try:
            signature = _signature(self._directory)
            if signature == self._signature:
                return self._adapters
            adapters = self._load(self._directory)
        except (ConfigError, OSError, ValueError) as exc:  # ValueError: undecodable file
            _log.error("adapter reload failed", extra=log_fields(reason=str(exc)))
            return self._adapters
        _log.info(
            "adapters reloaded",
            extra=log_fields(adapters=[a.config_version for a in adapters]),
        )
        self._signature = signature  # only after a good load: a failed one is retried
        self._adapters = adapters
        return adapters


def _signature(directory: Path) -> tuple[tuple[str, int, int], ...]:
    """(name, mtime_ns, size) of every adapter file of a directory, sorted."""
    files = [*directory.glob("*.yaml"), *directory.glob("*.yml")]
    return tuple(sorted((f.name, (st := f.stat()).st_mtime_ns, st.st_size) for f in files))


@dataclass(frozen=True, slots=True)
class _Applied:
    adapter: Adapter | SourceAdapter
    envelope: str


def _is_kind(adapter: Adapter | SourceAdapter, kind: Kind) -> bool:
    return isinstance(adapter, SourceAdapter) == (kind == "source")


class ControlFeed:
    """Adapters of one kind from the control plane, verified against the pinned key."""

    def __init__(self, config: ObserveConfig, kind: Kind, store: StateStore) -> None:
        """Pin the key (`ConfigError` if malformed) and load the last good set from the state."""
        self.kind: Kind = kind
        self._config = config
        self._store = store
        self._pinned: Pinned = load_pinned_key(config.adapter_public_key)
        self._client = ControlClient(config.core_endpoint, config.api_key)
        self._poll_s = config.adapters_poll_s
        self._etag: str | None = None
        self.next_due = 0.0
        self._applied: dict[str, _Applied] = {}
        for text in store.saved_adapters(kind):
            try:
                adapter = verify_entry(_json_object(text), self._pinned)
            except ConfigError as exc:
                _log.warning("saved adapter dropped", extra=log_fields(reason=str(exc)))
                continue
            if _is_kind(adapter, kind):
                self._applied[adapter.name] = _Applied(adapter, text)
        if self._applied:
            _log.info(
                "adapters restored from state",
                extra=log_fields(
                    adapters=[a.adapter.config_version for a in self._applied.values()]
                ),
            )

    def refresh(self) -> Sequence[Adapter | SourceAdapter]:
        """Poll the control plane if due; on any failure keep what is applied."""
        if time.monotonic() >= self.next_due:
            self.next_due = time.monotonic() + self._poll_s
            try:
                self._poll()
            except FetchError as exc:
                _log.warning("adapter poll failed", extra=log_fields(reason=str(exc)))
        return [a.adapter for a in self._applied.values()]

    def _poll(self) -> None:
        response = self._client.fetch(self._etag)
        if response is None:
            _log.debug("adapters not modified")
            return
        new: dict[str, _Applied] = {}
        rejected = False  # an unverifiable entry is never evidence that an adapter was removed
        for entry in response.entries:
            try:
                adapter = verify_entry(entry, self._pinned)
            except ConfigError as exc:
                _log.error("adapter rejected", extra=log_fields(reason=str(exc)))
                rejected = True
                continue
            if not _is_kind(adapter, self.kind):
                continue
            try:
                self._check_connection(adapter)
            except ConfigError as exc:
                _log.error("adapter rejected", extra=log_fields(reason=str(exc)))
                rejected = True
                continue
            if adapter.name in new:
                _log.error(
                    "adapter rejected", extra=log_fields(reason=f"{adapter.name}: duplicate")
                )
                rejected = True
                continue
            new[adapter.name] = _Applied(adapter, json.dumps(entry, sort_keys=True))
        if rejected:  # removal only when the whole response verified
            for name in self._applied.keys() - new.keys():
                new[name] = self._applied[name]
        self._commit(new)
        # A response with a rejected entry is not remembered: the next poll fetches it again in
        # full, so a transient fault (tampered or truncated in transit) heals without a restart.
        self._etag = None if rejected else response.etag

    def _check_connection(self, adapter: Adapter | SourceAdapter) -> None:
        """Raise `ConfigError` if the connection the adapter names is not configured."""
        if isinstance(adapter, SourceAdapter):
            self._config.source_root(adapter.connection)
        else:
            self._config.dsn(adapter.connection)

    def _commit(self, new: dict[str, _Applied]) -> None:
        old = self._applied
        for name, item in new.items():
            before = old.get(name)
            if before is None or before.adapter.config_version != item.adapter.config_version:
                _log.info(
                    "adapter applied",
                    extra=log_fields(
                        adapter=name,
                        config_version=item.adapter.config_version,
                        previous=before.adapter.config_version if before else None,
                    ),
                )
        for name in old.keys() - new.keys():
            _log.info("adapter removed", extra=log_fields(adapter=name))
        if {n: a.envelope for n, a in new.items()} != {n: a.envelope for n, a in old.items()}:
            self._store.save_adapters(self.kind, {n: a.envelope for n, a in new.items()})
        self._applied = new


def _json_object(text: str) -> dict[str, object]:
    try:
        parsed: object = json.loads(text)
    except ValueError:
        raise ConfigError("saved adapter is not JSON") from None
    if not isinstance(parsed, dict):
        raise ConfigError("saved adapter is not an object")
    return {str(k): v for k, v in parsed.items()}
