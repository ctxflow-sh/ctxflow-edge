"""Generate the conformance vectors shipped in `ctxflow-semconv`.

Usage: `python tools/vectors_gen.py` writes the files to `conformance/` of the
`ctxflow_semconv` package; `--check` fails if the committed files differ from what the reference
implementation produces.

The vectors are language-neutral JSON: the Python SDK passes them in pytest and the JS and PHP
SDKs run the same files. The cases are written here; the expected
values are computed by the reference implementation, and were first checked against the retired
edge worker's original one (same results on every case and on a random fuzz). The files are the
source of truth: change a case only with a reason, never to make an implementation pass.

Files:
- `source-hash.json`: document bytes -> sha256 (`ctxflow.source_hash`).
- `chunk-id.json`: coordinates of a chunk -> its deterministic id (C2).
- `text-hash.json`: text -> normalized text and sha256 (chunk identity, both sides of the index).
- `as-id.json`: a value of a chunk id field -> the id as the store holds it (`as_id`).
- `chunk-text-hashes.json`: the chunk texts of one write -> their text hashes (`chunk_text_hashes`).
- `config.json`: environment (`CTXFLOW_*`) -> the config, or the variable that is invalid.
- `identity.json`: baggage -> span attributes (and the keys that warn); `conversation()` arguments
  -> baggage, or the argument that is invalid.
- `data-read.json`: `data_read()` arguments -> the C7 attributes of a record read.
- `data-write.json`: `data_write()` arguments -> the C7 attributes of a record write (`data.write`).
- `data-operation.json`: `data_operation()` argument -> the C7 attribute of a declared operation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

from ctxflow_otel.config import Config
from ctxflow_otel.conversation import conversation
from ctxflow_otel.data_operation import data_operation
from ctxflow_otel.data_read import data_read
from ctxflow_otel.data_write import data_write
from ctxflow_otel.distro import _ENV_DEFAULTS
from ctxflow_otel.identity import MAX_VALUE_LENGTH, IdentityProcessor
from ctxflow_otel.ingest.common import chunk_id, chunk_text_hashes, source_hash
from ctxflow_otel.text import as_id, normalize_text, text_hash
from opentelemetry import baggage, context
from opentelemetry.sdk.trace import TracerProvider

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "packages" / "semconv" / "src" / "ctxflow_semconv" / "conformance"
TRACE = "0af7651916cd43dd8448eb211c80319c"

Json = dict[str, Any]


# --- text-hash.json ---------------------------------------------------------------------------

TEXT_CASES: list[str] = [
    "hello world",
    "  hello   world \n",
    "hello\tworld\r\nagain",
    "Hello World",
    "café",
    "café",
    "\u212b ngström",
    "Å ngström",
    "non\u00a0breaking\u2003and\u3000ideographic spaces",
    "zero\u200bwidth stays",
    "line\u2028separator\u2029paragraph\x85next",
    "\x1ccontrol\x1d separators are not whitespace",
    "한국어 텍스트",
    "emoji \U0001f600 text",
    "",
    "   \n\t ",
    "\ufefffoo bar\ufeff",  # BOM is not whitespace: kept, not trimmed
    "\ufeff",  # only a BOM: not empty after normalization
    "  \ufeff  foo  ",
    "\x85\u00a0\u3000\u2028\u2029 \t\n",  # only White_Space (NEL, NBSP, ideographic, LS, PS)
    "\u200b",  # a zero-width space alone is not whitespace
    "\u200b foo \u200b",
    "\u2003\u3000 padded\x85",  # edge white space of several kinds is trimmed
    "a\x85b\u2028c\u00a0d\u3000e",  # each kind between words is one space
    "cafe\u0301   au\u00a0lait",  # NFD combining mark plus extra white space
    "Ame\u0301lie  Poulain",
    "\u1112\u1161\u11ab\u1100\u1173\u11af",  # Hangul jamo compose to syllables
    "\u0041\u030a\u0323",  # reordered combining marks: canonical ordering and composition
    "family \U0001f468\u200d\U0001f469\u200d\U0001f467 emoji",  # ZWJ sequence stays intact
    "flag \U0001f1ea\U0001f1f8  and  thumbs \U0001f44d\U0001f3fd",
    "\x1fx\x1c",  # ASCII separators are not whitespace
    "\u180ex\u200ay",  # Mongolian vowel separator is not whitespace; hair space is
]


def text_vectors() -> Json:
    """Normalized text and sha256 of every text case (`null` for no text)."""
    return {
        "algorithm": "sha256 over the UTF-8 bytes of the normalized text, as lowercase hex",
        "notes": [
            "Normalization: Unicode NFC, then every run of Unicode White_Space characters "
            "(U+0009-U+000D, U+0020, U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, "
            "U+202F, U+205F, U+3000) becomes one space, then trim. Case and other characters "
            "(zero-width space, ASCII separators U+001C-U+001F) are kept.",
            "A text with nothing left after normalization has no hash (`null`).",
            "No key: the hash is a plain sha256 (ADR-016).",
        ],
        "cases": [
            {"text": t, "normalized": normalize_text(t), "hash": text_hash(t)} for t in TEXT_CASES
        ],
    }


SOURCE_CASES: list[bytes] = [
    b"",
    b"hello world",
    b"  hello   world \n",  # whitespace is data: no normalization
    "caf\u00e9".encode(),
    "cafe\u0301".encode(),  # NFC is not applied either
    b"\x00\x01\xff\xfe binary",
    b"# Title\n\nA document with several lines.\r\nSecond line.\n",
]


def _source_text(data: bytes) -> Json:
    """`{"text": ...}` when `data` is valid UTF-8 (the reference hashes the string the same)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    assert source_hash(text) == source_hash(data)
    return {"text": text}


def source_vectors() -> Json:
    """sha256 of the bytes of every document case."""
    return {
        "algorithm": "sha256 over the document bytes as they are, as lowercase hex",
        "notes": [
            "`ctxflow.source_hash`: the bytes of the original document, with no normalization "
            "(text is not NFC-normalized and whitespace is kept: a changed byte is a new "
            "document). A string input is its UTF-8 bytes. No key: a plain sha256 (ADR-016).",
            "`data_hex` is the document as lowercase hex. `text` is the same document as a "
            "string, present when the bytes are valid UTF-8: the hash of the string is the hash "
            "of its UTF-8 bytes, so a helper that takes a string gives `hash` too.",
        ],
        "cases": [
            {"data_hex": d.hex(), "hash": hashlib.sha256(d).hexdigest(), **_source_text(d)}
            for d in SOURCE_CASES
        ],
    }


# Values a chunk id field may hold. JSON has no float/int split in JavaScript: a float with an
# integer value (1.0) would read as the integer 1 there, so only non-integral floats are cases.
AS_ID_CASES: list[object] = [
    "chunk-1",
    "",
    "  padded  ",  # no trimming
    "0",
    "caf\u00e9",
    "a:b/c",
    42,
    0,
    -7,
    2**53 + 1,  # beyond a JavaScript number: the reader keeps the digits (BigInt)
    1.5,
    1e300,
    True,
    False,
    None,
    ["a"],
    {"id": "a"},
]

CHUNK_TEXTS_CASES: list[list[str | None]] = [
    [],
    ["hello world"],
    ["a", "b", "a"],
    ["  hello   world \n", None, "", "   ", "caf\u00e9", "cafe\u0301"],
    ["\ufeff", "\u200b", "\x85\u00a0\u3000\u2028", "emoji \U0001f600"],
    [None, None],
]


def as_id_vectors() -> Json:
    """The id `as_id` gives for each value of a chunk id field."""
    return {
        "notes": [
            "`value` is the JSON value of the id field; `id` is the id as the store holds it: a "
            'string as it is (no trimming), an integer as its decimal digits, and `""` (no id) '
            "for anything else: a boolean, a float, a list, an object or a missing value.",
            "Integers beyond 2**53 must be read without loss (JavaScript `BigInt`, PHP "
            "`JSON_BIGINT_AS_STRING`).",
            "JavaScript cannot tell the float 1.0 from the integer 1 once parsed: the cases use "
            "only non-integral floats.",
        ],
        "cases": [{"value": v, "id": as_id(v)} for v in AS_ID_CASES],
    }


def chunk_text_hashes_vectors() -> Json:
    """The text hashes of the chunk texts of each write (`""` where a chunk has no text)."""
    return {
        "notes": [
            "`texts` are the chunk texts of one write (`null` is a chunk without text); `hashes` "
            'has one entry per text, in order: the text hash (`text-hash.json`), or `""` when '
            "no text is left after normalization.",
        ],
        "cases": [{"texts": t, "hashes": chunk_text_hashes(t)} for t in CHUNK_TEXTS_CASES],
    }


ID_CASES: list[tuple[str, str, str, str]] = [
    ("kb/refund-policy.md", "v2", "llamaindex-sentence-1a2b3c4d5e", "kb/refund-policy.md:0"),
    ("kb/refund-policy.md", "v2", "llamaindex-sentence-1a2b3c4d5e", "kb/refund-policy.md:1"),
    ("kb/refund-policy.md", "v3", "llamaindex-sentence-1a2b3c4d5e", "kb/refund-policy.md:0"),
    ("doc.txt", "unversioned", "unstructured-by_title-0123456789", "o:0:0"),
    ("doc.txt", "unversioned", "unstructured-by_title-0123456789", "o:4:1:2"),
    (
        "h:0123456789ab",
        "h:cafebabecafe",
        "unstructured-by_title-0123456789",
        "h:0123456789abcdef:3",
    ),
]


def chunk_id_vectors() -> Json:
    """Chunk id (C2) of the coordinates of a chunk."""
    return {
        "algorithm": "uuid5(NAMESPACE, 'source_id|source_version|chunker_version|ordinal'), "
        "NAMESPACE = uuid5(NAMESPACE_DNS, 'ctxflow')",
        "notes": [
            "The ordinal of a document without a stable id is content-derived: `h:<first 16 hex of "
            "the sha256 of the text>` (same rule as `source-hash.json`). Other ordinals in the "
            "cases are inputs, not rules.",
            "The ids leave the process as the vector store holds them (ADR-016): no pseudonym.",
        ],
        "cases": [
            {
                "source_id": s,
                "source_version": v,
                "chunker_version": c,
                "ordinal": o,
                "id": chunk_id(s, v, c, o),
            }
            for s, v, c, o in ID_CASES
        ],
    }


# --- config.json ------------------------------------------------------------------------------

CONFIG_VARIABLES = ("CTXFLOW_DETERMINISTIC_IDS",)
CONFIG_CASES: list[tuple[str, dict[str, str]]] = [
    ("empty environment: defaults", {}),
    ("unrelated variables are ignored", {"HOME": "/root", "CTXFLOW_OTHER": "x"}),
    ("deterministic ids: on", {"CTXFLOW_DETERMINISTIC_IDS": "on"}),
    ("deterministic ids: any case, trimmed", {"CTXFLOW_DETERMINISTIC_IDS": " TRUE "}),
    ("deterministic ids: 1", {"CTXFLOW_DETERMINISTIC_IDS": "1"}),
    ("deterministic ids: yes", {"CTXFLOW_DETERMINISTIC_IDS": "yes"}),
    ("deterministic ids: off", {"CTXFLOW_DETERMINISTIC_IDS": "off"}),
    (
        "deterministic ids: another value is off, not an error",
        {"CTXFLOW_DETERMINISTIC_IDS": "maybe"},
    ),
    (
        "removed usage variables are ignored, even when invalid",
        {
            "CTXFLOW_USAGE": "maybe",
            "CTXFLOW_USAGE_THRESHOLD": "2",
            "CTXFLOW_USAGE_RETRIEVAL_TOOLS": "a",
        },
    ),
]


def _config_expected(env: dict[str, str]) -> Json:
    try:
        config = Config.from_env(env)
    except ValueError as exc:
        names = [v for v in CONFIG_VARIABLES if f"{v}=" in str(exc)]
        return {"error": names[0]}
    return {
        "config": {
            "deterministic_ids": config.deterministic_ids,
        }
    }


def config_vectors() -> Json:
    """The config of every environment case, or the variable that makes it fail."""
    return {
        "notes": [
            "`env` is the environment of the process (only the `CTXFLOW_*` variables matter); "
            "`expected.config` is the result, `expected.error` the variable that is invalid "
            "(the SDK fails at start-up and names it).",
            "`otel_env_defaults`: the `OTEL_*` variables the SDK sets when the user did not (a "
            "value the user set wins).",
            "Values are trimmed of Unicode white space (Python `str.strip()`: U+00A0 and the "
            "other White_Space characters too; PHP `trim()` and JavaScript `trim()` differ: use a "
            "Unicode-aware trim).",
            "`CTXFLOW_USAGE*` variables were removed in 0.2.2: no SDK reads them, any value.",
        ],
        "otel_env_defaults": dict(_ENV_DEFAULTS),
        "cases": [
            {"name": name, "env": env, "expected": _config_expected(env)}
            for name, env in CONFIG_CASES
        ],
    }


# --- identity.json ----------------------------------------------------------------------------

_MAX = MAX_VALUE_LENGTH
INT64_MAX = 2**63 - 1
SAFE_INT_MAX = 2**53 - 1  # the largest integer a JavaScript number holds exactly
# Four UTF-8 bytes and two UTF-16 units each: the length is in code points, in every language.
_ASTRAL = "\U0001f600"
IDENTITY_CASES: list[tuple[str, dict[str, str]]] = [
    ("no baggage: no attributes", {}),
    ("conversation id only", {"gen_ai.conversation.id": "conv-1"}),
    (
        "all four keys",
        {
            "gen_ai.conversation.id": "conv-1",
            "user.id": "user-7",
            "session.id": "sess-3",
            "ctxflow.turn": "4",
        },
    ),
    (
        "a title in the baggage is not copied (it is never baggage)",
        {"gen_ai.conversation.id": "c", "ctxflow.conversation.title": "Alta de empleado"},
    ),
    ("other baggage keys are not copied", {"tenant": "acme", "gen_ai.conversation.id": "c"}),
    ("values are kept as they are: no trim", {"user.id": "  padded  "}),
    ("an empty string is kept", {"session.id": ""}),
    ("unicode values", {"user.id": "usuario-ñ-你好"}),
    ("a value of exactly 256 characters is kept", {"user.id": "u" * _MAX}),
    ("a value of 257 characters is dropped, with a warning", {"user.id": "u" * (_MAX + 1)}),
    (
        "length counts characters, not bytes or UTF-16 units (256 astral characters are kept)",
        {"gen_ai.conversation.id": _ASTRAL * _MAX},
    ),
    (
        "257 astral characters are dropped",
        {"gen_ai.conversation.id": _ASTRAL * (_MAX + 1)},
    ),
    (
        "one long value does not drop the others",
        {"session.id": "s" * (_MAX + 1), "user.id": "u", "ctxflow.turn": "1"},
    ),
    ("turn: zero", {"ctxflow.turn": "0"}),
    ("turn: leading zeros", {"ctxflow.turn": "007"}),
    ("turn: int64 maximum", {"ctxflow.turn": str(INT64_MAX)}),
    ("turn: above int64 is dropped, with a warning", {"ctxflow.turn": str(INT64_MAX + 1)}),
    ("turn: negative is dropped, with a warning", {"ctxflow.turn": "-1"}),
    ("turn: a decimal is dropped, with a warning", {"ctxflow.turn": "1.5"}),
    ("turn: surrounding space is dropped, with a warning", {"ctxflow.turn": " 1"}),
    ("turn: a plus sign is dropped, with a warning", {"ctxflow.turn": "+1"}),
    ("turn: not a number is dropped, with a warning", {"ctxflow.turn": "first"}),
    ("turn: empty is dropped, with a warning", {"ctxflow.turn": ""}),
    (
        "turn: only ASCII digits count (Arabic-Indic digits are dropped)",
        {"ctxflow.turn": "١٢"},
    ),
    (
        "a bad turn does not drop the other keys",
        {"gen_ai.conversation.id": "c", "ctxflow.turn": "x"},
    ),
]

# Arguments of `conversation(...)`; an absent key is not passed.
CONVERSATION_CASES: list[tuple[str, Json]] = [
    ("conversation id only", {"conversation_id": "c1"}),
    (
        "all arguments",
        {"conversation_id": "c1", "user_id": "u1", "session_id": "s1", "turn": 3},
    ),
    (
        "title: the baggage never holds a title",
        {"conversation_id": "c1", "title": "Alta de empleado"},
    ),
    ("turn zero", {"conversation_id": "c1", "turn": 0}),
    ("turn as a digit string is accepted", {"conversation_id": "c1", "turn": "3"}),
    ("turn as a negative string is an error", {"conversation_id": "c1", "turn": "-1"}),
    ("turn as text is an error", {"conversation_id": "c1", "turn": "x"}),
    ("turn as a boolean is an error", {"conversation_id": "c1", "turn": True}),
    ("turn as a decimal number is an error", {"conversation_id": "c1", "turn": 1.5}),
    ("turn int64 maximum", {"conversation_id": "c1", "turn": INT64_MAX}),
    ("a value of exactly 256 characters", {"conversation_id": "c" * _MAX}),
    ("256 astral characters", {"conversation_id": _ASTRAL * _MAX}),
    ("empty conversation id is an error", {"conversation_id": ""}),
    ("leading space is an error", {"conversation_id": " c1"}),
    ("trailing space is an error", {"conversation_id": "c1 "}),
    ("whitespace only is an error", {"conversation_id": "  "}),
    ("257 characters is an error", {"conversation_id": "c" * (_MAX + 1)}),
    ("257 astral characters is an error", {"conversation_id": _ASTRAL * (_MAX + 1)}),
    ("empty user id is an error", {"conversation_id": "c1", "user_id": ""}),
    ("user id with a trailing newline is an error", {"conversation_id": "c1", "user_id": "u\n"}),
    (
        "session id of 257 characters is an error",
        {"conversation_id": "c1", "session_id": "s" * (_MAX + 1)},
    ),
    ("negative turn is an error", {"conversation_id": "c1", "turn": -1}),
    ("turn above int64 is an error", {"conversation_id": "c1", "turn": INT64_MAX + 1}),
]


def _int64_only(turn: object) -> bool:
    """A valid turn that needs more than 53 bits."""
    try:
        return SAFE_INT_MAX < int(str(turn)) <= INT64_MAX
    except ValueError:
        return False


def _flag(turn: object) -> Json:
    return {"int64_only": True} if _int64_only(turn) else {}


class _Warnings(logging.Handler):
    """Collects the baggage keys the identity processor warned about."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.keys: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if isinstance(record.args, tuple):
            self.keys.append(str(record.args[0]))


def _identity_expected(entries: dict[str, str]) -> Json:
    """Run the real processor: start a span under this baggage and read its attributes."""
    handler = _Warnings()
    logger = logging.getLogger("ctxflow_otel.identity")
    logger.addHandler(handler)
    provider = TracerProvider()
    provider.add_span_processor(IdentityProcessor())
    ctx = context.get_current()
    for key, value in entries.items():
        ctx = baggage.set_baggage(key, value, ctx)
    token = context.attach(ctx)
    try:
        span = provider.get_tracer("vectors").start_span("probe")
    finally:
        context.detach(token)
        logger.removeHandler(handler)
    attributes = dict(sorted((getattr(span, "attributes", None) or {}).items()))
    return {"attributes": attributes, "warnings": sorted(handler.keys)}


def _conversation_expected(args: Json) -> Json:
    try:
        block = conversation(**args)
    except ValueError as exc:
        # The message starts with the name of the argument that is invalid.
        return {"error": str(exc).split(" ", 1)[0]}
    with block:
        entries = baggage.get_all()
    return {"baggage": {k: str(v) for k, v in sorted(entries.items())}}


def identity_vectors() -> Json:
    """Span attributes of every baggage case, and the baggage `conversation()` sets."""
    return {
        "notes": [
            "`cases`: the baggage entries in the context a span starts in (all values are "
            "strings, as on the wire) -> the identity attributes of the span. `warnings` lists "
            "the baggage keys the SDK warns about (one warning per key and process: the "
            "vector has one span per case). A dropped value never drops the other keys.",
            "Length is in Unicode code points, not bytes or UTF-16 units.",
            "`ctxflow.turn` is an integer attribute in [0, 2**63-1] (beyond 2**53 a JSON reader "
            "must keep the digits: JavaScript needs `BigInt`); the other three are strings.",
            "A JSON reader MUST decode integers beyond 2**53 without loss, both in "
            "`expected.attributes` (`ctxflow.turn`) and in `conversation[].args.turn` "
            "(JavaScript: a `BigInt` reviver or the source text; PHP: `JSON_BIGINT_AS_STRING`).",
            "A case with `int64_only: true` has a valid turn above 2**53-1. An SDK whose "
            "OpenTelemetry attribute API cannot hold an int64 (JavaScript) does not copy it: "
            "the attribute is absent and the SDK warns about the key, as for an invalid turn; "
            "it may also skip the case. The scenarios (tier 2) never use such a turn.",
            "`conversation`: the arguments of the `conversation()` helper -> the baggage it sets "
            "(values as strings), or `error`: the argument that is invalid. `turn` may be an "
            "integer or a string of ASCII digits (a boolean is not an integer; the baggage keeps "
            "the text). Unlike the span side, the helper rejects bad values (it fails where the "
            "app writes them).",
        ],
        "cases": [
            {
                "name": name,
                **_flag(entries.get("ctxflow.turn")),
                "baggage": entries,
                "expected": _identity_expected(entries),
            }
            for name, entries in IDENTITY_CASES
        ],
        "conversation": [
            {
                "name": name,
                **_flag(args.get("turn")),
                "args": args,
                "expected": _conversation_expected(args),
            }
            for name, args in CONVERSATION_CASES
        ],
    }


# --- data-read.json ---------------------------------------------------------------------------

# Ids that are not all ids (a boolean, a decimal, null, a list, an object, empty), and versions.
MIXED_IDS: list[Any] = ["a1", True, 1.5, None, ["x"], {"id": "y"}, "", "b2"]
MIXED_VERSIONS: list[Any] = ["1", "2", "3", "4", "5", "6", "7", "8"]

# Arguments of `data_read(...)`; an absent key is not passed. Booleans, floats and containers are
# never ids. No float with an integral value (`1.0`): JavaScript reads it as the integer 1.
DATA_READ_CASES: list[tuple[str, Json]] = [
    (
        "one api record with its version",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1003"], "versions": ["7"]},
    ),
    (
        "three sql records, one version each",
        {
            "kind": "sql",
            "source": "client.orders",
            "ids": ["a1", "b2", "c3"],
            "versions": ["2026-11-30T10:00:00Z", "5", '"etag-9"'],
        },
    ),
    (
        "no versions: the key is left out",
        {"kind": "sql", "source": "client.orders", "ids": ["a1", "b2"]},
    ),
    (
        "null versions: the key is left out",
        {"kind": "sql", "source": "client.orders", "ids": ["a1"], "versions": None},
    ),
    (
        "an aggregate has no primary key: empty ids, no id is invented",
        {"kind": "sql", "source": "client.orders", "ids": [], "versions": []},
    ),
    (
        "integer ids and versions are their decimal digits",
        {"kind": "sql", "source": "client.orders", "ids": [1003, 0, -4], "versions": [7, 0, 2]},
    ),
    (
        "an integer beyond 2**53 keeps its digits",
        {"kind": "sql", "source": "client.orders", "ids": [SAFE_INT_MAX + 2]},
    ),
    (
        "ids are kept as they are: no trim, no case change",
        {"kind": "api", "source": "GET /customers/{id}", "ids": [" A-1 ", "a-1"]},
    ),
    (
        "unicode ids",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["cliente-ñ-你好"]},
    ),
    (
        "an entry that is not an id is empty and keeps its position",
        {
            "kind": "sql",
            "source": "client.orders",
            "ids": MIXED_IDS,
            "versions": MIXED_VERSIONS,
        },
    ),
    (
        "a duplicate id is kept: the core keeps the first position",
        {"kind": "sql", "source": "client.orders", "ids": ["a1", "a1"], "versions": ["1", "2"]},
    ),
    (
        "versions of another length are passed as they are, never padded",
        {"kind": "sql", "source": "client.orders", "ids": ["a1", "b2", "c3"], "versions": ["1"]},
    ),
    (
        "an empty or invalid version keeps its position",
        {
            "kind": "sql",
            "source": "client.orders",
            "ids": ["a1", "b2", "c3"],
            "versions": ["", None, 9],
        },
    ),
    (
        "ids that are not a list are no ids",
        {"kind": "sql", "source": "client.orders", "ids": "a1", "versions": ["1"]},
    ),
    (
        "a source that is empty gives no attributes",
        {"kind": "sql", "source": "", "ids": ["a1"], "versions": ["1"]},
    ),
    (
        "a source that is not text gives no attributes",
        {"kind": "sql", "source": 7, "ids": ["a1"]},
    ),
    (
        "a source with a slash is kept whole",
        {"kind": "api", "source": "GET /customers/{id}/orders", "ids": ["1"]},
    ),
    (
        "an unknown kind is left out",
        {"kind": "graphql", "source": "client.orders", "ids": ["a1"]},
    ),
    (
        "a kind or a status that is a list or an object is left out, never an error",
        {"kind": ["sql"], "source": "client.orders", "ids": ["a1"], "status": {"OK": 1}},
    ),
    (
        "status, row count and truncated",
        {
            "kind": "sql",
            "source": "client.orders",
            "ids": ["a1"],
            "versions": ["1"],
            "status": "OK",
            "row_count": 1,
            "truncated": False,
        },
    ),
    (
        "an empty read",
        {
            "kind": "api",
            "source": "GET /customers/{id}",
            "ids": [],
            "status": "EMPTY",
            "row_count": 0,
        },
    ),
    (
        "a truncated read",
        {
            "kind": "sql",
            "source": "client.orders",
            "ids": ["a1", "b2"],
            "status": "OK",
            "row_count": 2,
            "truncated": True,
        },
    ),
    (
        "invalid status, row count and truncated are left out",
        {
            "kind": "sql",
            "source": "client.orders",
            "ids": ["a1"],
            "status": "ok",
            "row_count": -1,
            "truncated": "yes",
        },
    ),
    (
        "a boolean is no row count",
        {"kind": "sql", "source": "client.orders", "ids": ["a1"], "row_count": True},
    ),
    (
        "a decimal is no row count",
        {"kind": "sql", "source": "client.orders", "ids": ["a1"], "row_count": 1.5},
    ),
    (
        "title is trimmed",
        {
            "kind": "api",
            "source": "GET /customers/{id}",
            "ids": ["1003"],
            "title": "  Customer 1003 ",
        },
    ),
    (
        "a title of 256 characters is kept",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1"], "title": "t" * _MAX},
    ),
    (
        "a title of 257 characters is left out",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1"], "title": "t" * (_MAX + 1)},
    ),
    (
        "256 astral characters are kept",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1"], "title": _ASTRAL * _MAX},
    ),
    (
        "257 astral characters are left out",
        {
            "kind": "api",
            "source": "GET /customers/{id}",
            "ids": ["1"],
            "title": _ASTRAL * (_MAX + 1),
        },
    ),
    (
        "an empty title is left out",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1"], "title": "   "},
    ),
]


def data_read_vectors() -> Json:
    """The C7 attributes of every `data_read()` case."""
    return {
        "notes": [
            "`args`: the arguments of `data_read(kind, source, ids, versions, status, row_count, "
            "truncated, title)`; an absent key is not passed. `expected`: the attributes it "
            "returns (an empty object if `source` is empty or not text).",
            "An id or a version is as the app gave it (no trim, no hash): a non-empty string as it "
            "is, an integer as its decimal digits. Any other entry (a boolean, a decimal, null, a "
            'list, an object) is `""` and keeps its position: the core skips it and the other '
            "ranks do not move. `ids` that is not a list is `[]`.",
            "Versions are not padded, trimmed or cut to the length of the ids: the core ignores "
            "all versions if the lengths differ. No `versions` argument (or null) leaves the key "
            "out.",
            "`kind` and `status` outside the enums, a `row_count` that is not an integer >= 0 "
            "(a boolean is not one) and a `truncated` that is not a boolean are left out. A title "
            "is trimmed and must have 1 to 256 characters (code points).",
            "Integers beyond 2**53 in `args` must be decoded without loss (JavaScript: a `BigInt` "
            "reviver; PHP: `JSON_BIGINT_AS_STRING`, the digits are the same).",
        ],
        "cases": [
            {
                "name": name,
                "args": args,
                "expected": dict(sorted(data_read(**args).items())),
            }
            for name, args in DATA_READ_CASES
        ],
    }


# --- data-write.json --------------------------------------------------------------------------

# Arguments of `data_write(...)`; an absent key is not passed. Ids and versions follow `data_read`.
DATA_WRITE_CASES: list[tuple[str, Json]] = [
    (
        "one record with its new version",
        {"source": "GET /customers/{id}", "ids": ["1003"], "versions": ["8"]},
    ),
    (
        "a batch of records, one version each",
        {
            "source": "client.orders",
            "ids": ["a1", "b2", "c3"],
            "versions": ["2026-11-30T10:00:00Z", "5", '"etag-9"'],
        },
    ),
    ("no versions: the key is left out", {"source": "client.orders", "ids": ["a1", "b2"]}),
    (
        "null versions: the key is left out",
        {"source": "client.orders", "ids": ["a1"], "versions": None},
    ),
    (
        "integer ids and versions are their decimal digits",
        {"source": "client.orders", "ids": [1003, 0, -4], "versions": [8, 0, 2]},
    ),
    (
        "ids are kept as they are: no trim, no case change",
        {"source": "client.orders", "ids": [" A-1 ", "a-1"], "versions": ["1", "2"]},
    ),
    (
        "an entry that is not an id is empty and keeps its position",
        {
            "source": "client.orders",
            "ids": MIXED_IDS,
            "versions": MIXED_VERSIONS,
        },
    ),
    (
        "versions of another length are passed as they are, never padded",
        {"source": "client.orders", "ids": ["a1", "b2", "c3"], "versions": ["1"]},
    ),
    (
        "ids that are not a list are no ids",
        {"source": "client.orders", "ids": "a1", "versions": ["1"]},
    ),
    ("an empty list of ids is kept", {"source": "client.orders", "ids": [], "versions": []}),
    (
        "a source that is empty gives no attributes",
        {"source": "", "ids": ["a1"], "versions": ["1"]},
    ),
    ("a source that is not text gives no attributes", {"source": 7, "ids": ["a1"]}),
]


def data_write_vectors() -> Json:
    """The C7 attributes of every `data_write()` case."""
    return {
        "notes": [
            "`args`: the arguments of `data_write(source, ids, versions)`; an absent key is not "
            "passed. `expected`: the attributes it returns (an empty object if `source` is empty "
            "or not text). The attributes go on a `data.write` span; one span carries a list of "
            "records.",
            "Ids and versions follow the rules of `data-read.json`: a non-empty string as it is, "
            'an integer as its decimal digits, any other entry `""` in its position; versions are '
            "never padded or trimmed; no `versions` argument (or null) leaves the key out.",
            "Integers beyond 2**53 in `args` must be decoded without loss (JavaScript: a `BigInt` "
            "reviver; PHP: `JSON_BIGINT_AS_STRING`, the digits are the same).",
        ],
        "cases": [
            {
                "name": name,
                "args": args,
                "expected": dict(sorted(data_write(**args).items())),
            }
            for name, args in DATA_WRITE_CASES
        ],
    }


# --- data-operation.json ----------------------------------------------------------------------

# The `operation` argument of `data_operation(...)`; anything that is not exactly one of the four
# values is left out.
DATA_OPERATION_CASES: list[tuple[str, Any]] = [
    ("read", "read"),
    ("write", "write"),
    ("update", "update"),
    ("delete", "delete"),
    ("a value outside the four is left out", "upsert"),
    ("the case matters", "READ"),
    ("no trim", " read"),
    ("an empty text is left out", ""),
    ("a value that is not text is left out", 7),
    ("null is left out", None),
]


def data_operation_vectors() -> Json:
    """The C7 attribute of every `data_operation()` case."""
    return {
        "notes": [
            "`args.operation`: the argument of `data_operation(operation)`. `expected`: the "
            "attributes it returns. Exactly `read`, `write`, `update` or `delete` gives "
            "`ctxflow.data.operation`; anything else (other text, other case, a padded text, "
            "empty, not text, null) gives an empty object and is never an error.",
            "The attribute goes on the span of the tool or of the call (for example "
            "`POST /graphql`).",
        ],
        "cases": [
            {
                "name": name,
                "args": {"operation": operation},
                "expected": dict(sorted(data_operation(operation).items())),
            }
            for name, operation in DATA_OPERATION_CASES
        ],
    }


FILES: dict[str, Any] = {
    "as-id.json": as_id_vectors,
    "chunk-text-hashes.json": chunk_text_hashes_vectors,
    "chunk-id.json": chunk_id_vectors,
    "config.json": config_vectors,
    "data-operation.json": data_operation_vectors,
    "data-read.json": data_read_vectors,
    "data-write.json": data_write_vectors,
    "identity.json": identity_vectors,
    "source-hash.json": source_vectors,
    "text-hash.json": text_vectors,
}


def main() -> int:
    """Write the vector files, or with `--check` compare them."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="fail if a committed file is stale")
    args = parser.parse_args()
    stale = False
    for name, build in FILES.items():
        text = json.dumps(build(), indent=2, ensure_ascii=False) + "\n"
        path = OUT / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                print(f"stale: {path.relative_to(ROOT)}; run `python tools/vectors_gen.py`")
                stale = True
        else:
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
