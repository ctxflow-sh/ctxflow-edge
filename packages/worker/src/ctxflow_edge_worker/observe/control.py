"""Adapters from the control plane: fetch `GET /v1/adapters` and verify each one.

Never trust the envelope.
Only the `document` is signed (Ed25519 over the UTF-8 JCS bytes). `name`, `kind` and `version`
are read from the verified document and `config_version` is recomputed and compared with the
envelope, so nothing the envelope says about identity is believed. A failed adapter is rejected
alone (see `feed.py`).
"""

import base64
import binascii
import hashlib
import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from urllib.request import HTTPRedirectHandler, Request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_public_key,
)

from ctxflow_edge_worker.config import ConfigError
from ctxflow_edge_worker.observe.adapter import Adapter, SourceAdapter, parse_document
from ctxflow_edge_worker.observe.jcs import canonical_json

__all__ = ["ControlClient", "FetchError", "Pinned", "Response", "load_pinned_key", "verify_entry"]

_ALGORITHM: Final = "Ed25519"
_RAW_KEY_LEN: Final = 32
_KEY_ID_LEN: Final = 16
_MAX_BODY: Final = 16 * 1024 * 1024
_TIMEOUT_S: Final = 15.0


@dataclass(frozen=True, slots=True)
class Pinned:
    """The public key the worker trusts and its id (first 16 hex of sha256 of the raw key)."""

    key: Ed25519PublicKey
    key_id: str


class FetchError(RuntimeError):
    """The control plane did not give a usable answer (network, status or body); no secrets."""


@dataclass(frozen=True, slots=True)
class Response:
    """A 200 answer: its strong ETag and the adapter entries (envelopes, still unverified)."""

    etag: str | None
    entries: list[dict[str, object]]


def load_pinned_key(text: str) -> Pinned:
    """Parse `CTXFLOW_ADAPTER_PUBLIC_KEY`: a PEM, or base64 of the raw 32 bytes."""
    try:
        if text.lstrip().startswith("-----BEGIN"):
            loaded = load_pem_public_key(text.encode())
            if not isinstance(loaded, Ed25519PublicKey):
                raise ConfigError("CTXFLOW_ADAPTER_PUBLIC_KEY is not an Ed25519 key")
            key = loaded
        else:
            raw = base64.b64decode(text, validate=True)
            if len(raw) != _RAW_KEY_LEN:
                raise ConfigError("CTXFLOW_ADAPTER_PUBLIC_KEY must hold 32 raw bytes (base64)")
            key = Ed25519PublicKey.from_public_bytes(raw)
    except (ValueError, binascii.Error):
        raise ConfigError("CTXFLOW_ADAPTER_PUBLIC_KEY is not a valid Ed25519 public key") from None
    raw_bytes = key.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return Pinned(key, hashlib.sha256(raw_bytes).hexdigest()[:_KEY_ID_LEN])


def verify_entry(entry: Mapping[str, object], pinned: Pinned) -> Adapter | SourceAdapter:
    """Verify one envelope and build its adapter. Raises `ConfigError` with a reason, no secrets.

    Checks, in order: algorithm, `keyId`, signature over the JCS bytes of `document`, the adapter
    schema, and `configVersion` against the one recomputed from the document.
    """
    document = entry.get("document")
    label = str(entry.get("name"))[:80] if isinstance(entry.get("name"), str) else "<unnamed>"
    if not isinstance(document, dict):
        raise ConfigError(f"{label}: the envelope has no document")
    if entry.get("signatureAlgorithm") != _ALGORITHM:
        raise ConfigError(f"{label}: unsupported signature algorithm")
    if entry.get("keyId") != pinned.key_id:
        raise ConfigError(f"{label}: signed by another key than the pinned one")
    signature = entry.get("signature")
    try:
        raw = base64.b64decode(signature if isinstance(signature, str) else "", validate=True)
        message = canonical_json(document).encode()
    except (binascii.Error, ValueError):
        raise ConfigError(f"{label}: malformed signature or document") from None
    try:
        pinned.key.verify(raw, message)
    except InvalidSignature:
        raise ConfigError(f"{label}: the signature does not match the document") from None
    adapter = parse_document(document, label)
    if entry.get("configVersion") != adapter.config_version:
        raise ConfigError(f"{label}: configVersion does not match the document")
    return adapter


class _NoRedirect(HTTPRedirectHandler):
    """Never follow a redirect: the API key must go only where the operator pointed it."""

    def redirect_request(self, *args: object) -> None:
        """Refuse every redirect."""
        return None


class ControlClient:
    """Reads `GET <endpoint>/v1/adapters` with the environment API key and `If-None-Match`."""

    def __init__(self, endpoint: str, api_key: str) -> None:
        """`endpoint` is the base URL of the control plane; `api_key` is never logged."""
        self._url = f"{endpoint.rstrip('/')}/v1/adapters"
        self._api_key = api_key
        self._opener = urllib.request.build_opener(_NoRedirect)

    def fetch(self, etag: str | None) -> Response | None:
        """The adapter entries, or `None` for `304` (nothing changed). Raises `FetchError`."""
        headers = {"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"}
        if etag is not None:
            headers["If-None-Match"] = etag
        request = Request(self._url, headers=headers, method="GET")
        try:
            with self._opener.open(request, timeout=_TIMEOUT_S) as resp:
                body = resp.read(_MAX_BODY + 1)
                new_etag = resp.headers.get("ETag")
        except urllib.error.HTTPError as exc:
            if exc.code == 304:  # noqa: PLR2004
                return None
            raise FetchError(f"control plane answered HTTP {exc.code}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            raise FetchError(f"control plane unreachable ({type(exc).__name__})") from None
        if len(body) > _MAX_BODY:
            raise FetchError("control plane answer is too large")
        try:
            parsed: object = json.loads(body)
        except (ValueError, RecursionError):  # RecursionError: nesting too deep for the parser
            raise FetchError("control plane answer is not JSON") from None
        adapters = parsed.get("adapters") if isinstance(parsed, dict) else None
        if not isinstance(adapters, list):
            raise FetchError("control plane answer has no adapters list")
        entries = [{str(k): v for k, v in a.items()} for a in adapters if isinstance(a, dict)]
        if len(entries) != len(adapters):
            raise FetchError("control plane answer holds a malformed adapter entry")
        return Response(new_etag, entries)
