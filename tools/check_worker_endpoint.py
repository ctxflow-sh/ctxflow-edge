"""Fail unless CTXFLOW_WORKER_ENDPOINT points at loopback, a private address or a dotless name."""

import ipaddress
import os
import sys
from urllib.parse import urlsplit


def is_private_host(host: str) -> bool:
    """True for loopback, RFC1918/ULA/link-local addresses and dotless names (compose services)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or "." not in host
    return ip.is_loopback or ip.is_private or ip.is_link_local


def main() -> int:
    """Check the env var (default http://127.0.0.1:4319); exit 1 on a public host."""
    url = os.environ.get("CTXFLOW_WORKER_ENDPOINT") or "http://127.0.0.1:4319"
    host = urlsplit(url).hostname or ""
    if not is_private_host(host):
        print(f"CTXFLOW_WORKER_ENDPOINT host '{host}' is not private: the worker gets raw text")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
