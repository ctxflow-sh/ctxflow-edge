"""RFC 8785 (JSON Canonicalization Scheme) for documents without floating-point numbers.

Adapters hold strings, integers, booleans, null, arrays and objects only, so the number rules of
the RFC reduce to plain integers. Anything else is refused instead of canonicalized wrongly.
"""

import json
from typing import Final

__all__ = ["canonical_json"]

_MAX_SAFE_INT: Final = 2**53 - 1


def canonical_json(value: object) -> str:
    """The JCS form of a JSON value: sorted keys (UTF-16 order), no whitespace, minimal escapes."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if abs(value) > _MAX_SAFE_INT:
            raise ValueError("integer outside the I-JSON range")
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(v) for v in value) + "]"
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda kv: str(kv[0]).encode("utf-16-be"))
        return (
            "{" + ",".join(f"{canonical_json(str(k))}:{canonical_json(v)}" for k, v in items) + "}"
        )
    raise ValueError(f"{type(value).__name__} is not canonicalizable")
