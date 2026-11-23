"""Read the documents of a source (directory or S3 bucket) as metadata and, at N2, a hash.

Level N1 reads what the store already knows of each original: S3 `ETag`, `LastModified` and size;
for a directory, mtime and size. Level N2 adds the sha256 of the original bytes, computed here, in
the customer's network: only the hash leaves, never bytes. An S3 object whose ETag and size did not
change since the last poll keeps its saved hash and is not downloaded again; a file of a directory
is read on every poll (mtime does not prove the content is the same).

The adapter is untrusted: it names a connection, and the worker maps that to a root in its own
environment. Symbolic links of a directory are not followed, so nothing outside the root is read.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from ctxflow_semconv import OBSERVE_ETAG, OBSERVE_LAST_MODIFIED, OBSERVE_SIZE, SOURCE_HASH

from ctxflow_edge_worker.config import ConfigError
from ctxflow_edge_worker.observe.adapter import SourceAdapter
from ctxflow_edge_worker.observe.emit import rfc3339
from ctxflow_edge_worker.observe.state import Stored

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

__all__ = ["SourceError", "SourceSnapshot", "read_source", "s3_client"]

_CHUNK = 1024 * 1024
_GONE: Final = frozenset({"NoSuchKey", "404"})
_S3_TIMEOUT_S: Final = 30


class SourceError(OSError):
    """The source could not be read (S3 request failed, root missing)."""


@dataclass(slots=True)
class SourceSnapshot:
    """Result of one read: the documents plus what was left out."""

    entries: dict[str, Stored] = field(default_factory=dict)
    duplicate_ids: int = 0  # documents that shared an id after the suffix was dropped
    vanished: int = 0  # read failed because the document was removed meanwhile


def s3_client() -> S3Client:
    """S3 client from the standard AWS environment (`AWS_*` variables, profile, endpoint URL)."""
    return boto3.client(
        "s3", config=Config(connect_timeout=_S3_TIMEOUT_S, read_timeout=_S3_TIMEOUT_S)
    )


def _document_id(adapter: SourceAdapter, relative: str) -> str:
    return str(PurePosixPath(relative).with_suffix("")) if adapter.id_without_suffix else relative


def _included(adapter: SourceAdapter, relative: str) -> bool:
    return any(fnmatch.fnmatchcase(relative, glob) for glob in adapter.include)


def _add(snap: SourceSnapshot, key: str, stored: Stored) -> None:
    """Fold one document into the snapshot; on a repeated id the smaller fingerprint wins."""
    old = snap.entries.get(key)
    if old is not None:
        snap.duplicate_ids += 1
    if old is None or stored.fingerprint < old.fingerprint:
        snap.entries[key] = stored


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _read_dir(adapter: SourceAdapter, root: str) -> SourceSnapshot:
    """Walk the directory: regular files only, no symbolic links."""
    base_root = Path(root).resolve()
    base = (base_root / adapter.prefix).resolve()
    if not base.is_dir() or not base.is_relative_to(base_root):
        raise SourceError(f"source {adapter.name}: directory not readable")
    snap = SourceSnapshot()

    def unreadable(exc: OSError) -> None:
        # A folder that cannot be listed would look like deleted documents: fail the poll.
        raise SourceError(f"source {adapter.name}: directory not readable") from exc

    for folder, subdirs, files in os.walk(base, followlinks=False, onerror=unreadable):
        subdirs.sort()
        for name in sorted(files):
            path = Path(folder, name)
            relative = path.relative_to(base).as_posix()
            if not _included(adapter, relative):
                continue
            try:
                info = path.lstat()  # a symbolic link is not a regular file here
                if not stat.S_ISREG(info.st_mode):  # also skips FIFOs, sockets, devices
                    continue
                digest = _sha256_file(path) if adapter.level == "N2" else None
            except FileNotFoundError:  # removed between listing and reading
                snap.vanished += 1
                continue
            attrs = {
                OBSERVE_LAST_MODIFIED: rfc3339(datetime.fromtimestamp(info.st_mtime, UTC)),
                OBSERVE_SIZE: str(info.st_size),
            }
            native = f"{info.st_mtime_ns}:{info.st_size}"
            if digest is not None:
                attrs[SOURCE_HASH] = digest
            _add(
                snap,
                _document_id(adapter, relative),
                Stored(digest or native, digest or native, attrs),
            )
    return snap


def _sha256_object(client: S3Client, bucket: str, key: str) -> str | None:
    """sha256 of an object, or `None` if it was deleted since it was listed."""
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in _GONE:
            return None
        raise
    digest = hashlib.sha256()
    try:
        for block in body.iter_chunks(_CHUNK):
            digest.update(block)
    finally:
        body.close()
    return digest.hexdigest()


def _read_s3(
    adapter: SourceAdapter, bucket: str, client: S3Client, previous: Mapping[str, Stored]
) -> SourceSnapshot:
    """List the bucket under the prefix; at N2 hash new or changed objects."""
    prefix = f"{adapter.prefix}/" if adapter.prefix else ""
    snap = SourceSnapshot()
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            relative = key[len(prefix) :]
            if not relative or relative.endswith("/") or not _included(adapter, relative):
                continue
            etag = obj.get("ETag", "").strip('"')
            size = obj["Size"]
            attrs = {
                OBSERVE_LAST_MODIFIED: rfc3339(obj["LastModified"]),
                OBSERVE_SIZE: str(size),
            }
            if etag:
                attrs[OBSERVE_ETAG] = etag
            # LastModified is part of the N1 fingerprint: a republish with identical bytes keeps
            # the ETag and size but is still a new publication.
            native = f"{etag}:{size}:{attrs[OBSERVE_LAST_MODIFIED]}"
            doc_id = _document_id(adapter, relative)
            if adapter.level == "N2":
                old = previous.get(doc_id)
                if (
                    old is not None
                    and etag
                    and old.attrs.get(OBSERVE_ETAG) == etag
                    and old.attrs.get(OBSERVE_SIZE) == str(size)
                ):
                    attrs[SOURCE_HASH] = old.attrs.get(SOURCE_HASH) or ""
                if not attrs.get(SOURCE_HASH):
                    digest = _sha256_object(client, bucket, key)
                    if digest is None:  # deleted between listing and download
                        snap.vanished += 1
                        continue
                    attrs[SOURCE_HASH] = digest
            digest = attrs.get(SOURCE_HASH)
            _add(snap, doc_id, Stored(digest or native, digest or etag or native, attrs))
    return snap


def read_source(
    adapter: SourceAdapter,
    root: str,
    client: S3Client | None,
    previous: Mapping[str, Stored],
) -> SourceSnapshot:
    """Snapshot of the source: `{document id: Stored}` plus counters.

    `previous` is the saved snapshot, used only to skip re-hashing unchanged S3 objects. Raises
    `SourceError` (an `OSError`) when the source cannot be read.
    """
    if adapter.backend == "dir":
        return _read_dir(adapter, root)
    if client is None:
        raise ConfigError(f"source {adapter.name}: no S3 client")
    try:
        return _read_s3(adapter, root, client, previous)
    except (BotoCoreError, ClientError) as exc:
        raise SourceError(f"source {adapter.name}: S3 read failed: {type(exc).__name__}") from exc
