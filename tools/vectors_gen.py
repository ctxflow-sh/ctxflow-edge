"""Generate the conformance vectors shipped in `ctxflow-semconv`.

Usage: `python tools/vectors_gen.py` writes the files to `conformance/` of the
`ctxflow_semconv` package; `--check` fails if the committed files differ from what the reference
implementation produces.

The vectors are language-neutral JSON: the Python SDK passes them in pytest and the JS and PHP
SDKs run the same files. The cases are written here; the expected
values are computed by the reference implementation. The files are the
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
- `source-modified-at.json`: a value -> the `ctxflow.source_modified_at` attribute of
  `source_modified_at_attributes()`, and whether it logs a warning.
- `plain-value.json`: a value a step takes or makes -> its id and basis (`plain_value_id`), and the
  arguments of `artifact()` -> the artifact, or the argument that is invalid.
- `step.json`: the arguments of `step_attributes()` -> the C8 attributes of a step, or the argument
  that is invalid.
- `prompt.json`: `prompt()`: seed, key and variants -> version; prompt text and variables ->
  rendered text; arguments and download answers that are refused.

`prompt.json` is the exception to "computed by the reference implementation": its expected values
are written here or computed by `_prompt_bucket` and `_prompt_version`, which follow the rules of
`docs/sdk-spec.md` section 4.11 and do not import the SDK.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, cast

from ctxflow_otel.config import Config
from ctxflow_otel.conversation import conversation
from ctxflow_otel.data_operation import data_operation
from ctxflow_otel.data_read import data_read
from ctxflow_otel.data_write import data_write
from ctxflow_otel.distro import _ENV_DEFAULTS
from ctxflow_otel.identity import MAX_VALUE_LENGTH, IdentityProcessor
from ctxflow_otel.ingest import common as ingest_common
from ctxflow_otel.ingest.common import (
    chunk_id,
    chunk_text_hashes,
    source_hash,
    source_modified_at_attributes,
)
from ctxflow_otel.pipeline import (
    Artifact,
    PlainValue,
    artifact,
    pipeline,
    plain_value_id,
    step_attributes,
)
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
            "No key: the hash is a plain sha256.",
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
            "document). A string input is its UTF-8 bytes. No key: a plain sha256.",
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


ID_CASES: list[tuple[str, str, str, str | int]] = [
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
    ("kb/caf\u00e9-\u65e5\u672c.md", "v1", "llamaindex-sentence-1a2b3c4d5e", "kb/caf\u00e9.md:0"),
    # Integer ordinals are their decimal digits (a safe integer in JavaScript, an int in PHP).
    ("doc.txt", "v1", "fixed-size-512", 0),
    ("doc.txt", "v1", "fixed-size-512", 7),
    ("doc.txt", "v1", "fixed-size-512", 9007199254740991),
    # Past 2**53 an ordinal is a string (or a bigint in JavaScript): the same id as the integer.
    ("doc.txt", "v1", "fixed-size-512", "1000000000000000000000"),
]
# Numbers that JavaScript rejects as an ordinal (not a safe integer): the caller passes a string or
# a bigint. Python and PHP take an int of any size, so no case of the cases above is one of these.
JS_REJECTED_ORDINALS: list[float] = [1.5, 9007199254740992, 1e21]


def chunk_id_vectors() -> Json:
    """Chunk id (C2) of the coordinates of a chunk."""
    return {
        "algorithm": "uuid5(NAMESPACE, 'source_id|source_version|chunker_version|ordinal'), "
        "NAMESPACE = uuid5(NAMESPACE_DNS, 'ctxflow')",
        "notes": [
            "The ordinal of a document without a stable id is content-derived: `h:<first 16 hex of "
            "the sha256 of the text>` (same rule as `source-hash.json`). Other ordinals in the "
            "cases are inputs, not rules.",
            "The ids leave the process as the vector store holds them: no pseudonym.",
            "An integer `ordinal` is its decimal digits, as is the same number as a string. "
            "`js_rejected_ordinals` are JavaScript numbers that are not safe integers: "
            "`chunkId` throws a `TypeError` for them (pass a string or a bigint instead).",
        ],
        "js_rejected_ordinals": JS_REJECTED_ORDINALS,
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
CID = "ctxflow.conversation.id"
UID = "ctxflow.end_user.id"
IDENTITY_CASES: list[tuple[str, dict[str, str]]] = [
    ("no baggage: no attributes", {}),
    ("conversation id only", {CID: "conv-1"}),
    ("both identity keys", {CID: "conv-1", UID: "user-7"}),
    (
        "a title in the baggage is not copied (it is never baggage)",
        {CID: "c", "ctxflow.conversation.title": "Alta de empleado"},
    ),
    ("other baggage keys are not copied", {"tenant": "acme", CID: "c"}),
    (
        "the names of other conventions are not copied",
        {"gen_ai.conversation.id": "c", "session.id": "s", "user.id": "u", "ctxflow.turn": "4"},
    ),
    ("values are kept as they are: no trim", {UID: "  padded  "}),
    ("an empty string is kept", {UID: ""}),
    ("unicode values", {UID: "usuario-ñ-你好"}),
    ("a value of exactly 256 characters is kept", {UID: "u" * _MAX}),
    ("a value of 257 characters is kept", {UID: "u" * (_MAX + 1)}),
    (
        "length counts characters, not bytes or UTF-16 units (256 astral characters are kept)",
        {CID: _ASTRAL * _MAX},
    ),
    (
        "257 astral characters are kept",
        {CID: _ASTRAL * (_MAX + 1)},
    ),
    (
        "a long value and a short one are both kept",
        {CID: "c" * (_MAX + 1), UID: "u"},
    ),
    (
        "pipeline keys are copied",
        {
            "ctxflow.pipeline.id": "run-1",
            "ctxflow.pipeline.name": "crm-sync",
            "ctxflow.pipeline.parent_id": "run-0",
        },
    ),
    ("pipeline id only", {"ctxflow.pipeline.id": "run-1"}),
    (
        "pipeline and conversation keys live together",
        {
            CID: "conv-1",
            UID: "user-7",
            "ctxflow.pipeline.id": "run-1",
            "ctxflow.pipeline.name": "crm-sync",
        },
    ),
    ("an empty pipeline name is kept", {"ctxflow.pipeline.name": ""}),
    ("a pipeline id of 256 characters is kept", {"ctxflow.pipeline.id": "p" * _MAX}),
    (
        "a pipeline id of 257 characters is kept",
        {"ctxflow.pipeline.id": "p" * (_MAX + 1)},
    ),
    (
        "pipeline name of 256 and parent of 257 astral characters are kept",
        {
            "ctxflow.pipeline.name": _ASTRAL * _MAX,
            "ctxflow.pipeline.parent_id": _ASTRAL * (_MAX + 1),
        },
    ),
    (
        "one long pipeline value does not drop the others",
        {
            "ctxflow.pipeline.id": "run-1",
            "ctxflow.pipeline.name": "n" * (_MAX + 1),
            CID: "c",
        },
    ),
]

# `pipeline(...)`: the baggage of the context it is called in, its arguments (an absent key is
# not passed), and below the baggage it sets or the argument that is invalid.
_OUTER = {
    "ctxflow.pipeline.id": "outer",
    "ctxflow.pipeline.name": "outer-job",
    "ctxflow.pipeline.parent_id": "grand",
}
PIPELINE_CASES: list[tuple[str, dict[str, str], Json]] = [
    ("no pipeline outside: id only, no parent", {}, {"pipeline_id": "run-1"}),
    ("a name", {}, {"pipeline_id": "run-1", "name": "crm-sync"}),
    (
        "another pipeline outside: it is the parent, and its name is not inherited",
        {"ctxflow.pipeline.id": "outer", "ctxflow.pipeline.name": "outer-job"},
        {"pipeline_id": "run-2"},
    ),
    (
        "an explicit parent wins over the pipeline outside",
        {"ctxflow.pipeline.id": "outer"},
        {"pipeline_id": "run-2", "parent": "other"},
    ),
    (
        "an explicit parent without a pipeline outside",
        {},
        {"pipeline_id": "run-2", "parent": "run-1"},
    ),
    (
        "the same id reopens the pipeline: parent and name are kept",
        _OUTER,
        {"pipeline_id": "outer"},
    ),
    (
        "the same id with a name: the name wins, the parent is kept",
        _OUTER,
        {"pipeline_id": "outer", "name": "renamed"},
    ),
    (
        "the same id with a parent: the parent wins, the name is kept",
        _OUTER,
        {"pipeline_id": "outer", "parent": "adopted"},
    ),
    (
        "another id with a name",
        {"ctxflow.pipeline.id": "outer", "ctxflow.pipeline.name": "outer-job"},
        {"pipeline_id": "run-2", "name": "child-job"},
    ),
    (
        "another id: the parent of the pipeline outside is not inherited",
        _OUTER,
        {"pipeline_id": "run-2"},
    ),
    (
        "a parent left in the baggage without a pipeline is removed",
        {"ctxflow.pipeline.parent_id": "stale"},
        {"pipeline_id": "run-1"},
    ),
    (
        "other baggage keys are kept",
        {"gen_ai.conversation.id": "conv-1", "tenant": "acme"},
        {"pipeline_id": "run-1", "name": "crm-sync"},
    ),
    ("a pipeline id of exactly 256 characters", {}, {"pipeline_id": "p" * _MAX}),
    ("256 astral characters", {}, {"pipeline_id": _ASTRAL * _MAX}),
    ("the parent is the pipeline itself: an error", {}, {"pipeline_id": "a", "parent": "a"}),
    ("empty pipeline id is an error", {}, {"pipeline_id": ""}),
    ("leading space is an error", {}, {"pipeline_id": " run-1"}),
    ("trailing newline is an error", {}, {"pipeline_id": "run-1\n"}),
    ("an id of 257 characters", {}, {"pipeline_id": "p" * (_MAX + 1)}),
    ("an id of 257 astral characters", {}, {"pipeline_id": _ASTRAL * (_MAX + 1)}),
    ("empty name is an error", {}, {"pipeline_id": "run-1", "name": ""}),
    ("name with surrounding space is an error", {}, {"pipeline_id": "run-1", "name": "job "}),
    ("a name of 257 characters", {}, {"pipeline_id": "r", "name": "n" * (_MAX + 1)}),
    ("empty parent is an error", {}, {"pipeline_id": "run-1", "parent": ""}),
    ("parent with surrounding space is an error", {}, {"pipeline_id": "r", "parent": " up"}),
]

# Arguments of `conversation(...)`; an absent key is not passed.
CONVERSATION_CASES: list[tuple[str, Json]] = [
    ("conversation id only", {"conversation_id": "c1"}),
    ("all arguments", {"conversation_id": "c1", "end_user_id": "u1", "title": "Alta de empleado"}),
    (
        "title: the baggage never holds a title",
        {"conversation_id": "c1", "title": "Alta de empleado"},
    ),
    ("a value of exactly 256 characters", {"conversation_id": "c" * _MAX}),
    ("256 astral characters", {"conversation_id": _ASTRAL * _MAX}),
    ("empty conversation id is an error", {"conversation_id": ""}),
    ("leading space is an error", {"conversation_id": " c1"}),
    ("trailing space is an error", {"conversation_id": "c1 "}),
    ("whitespace only is an error", {"conversation_id": "  "}),
    ("a value of 257 characters", {"conversation_id": "c" * (_MAX + 1)}),
    ("257 astral characters", {"conversation_id": _ASTRAL * (_MAX + 1)}),
    ("empty user id is an error", {"conversation_id": "c1", "end_user_id": ""}),
    (
        "user id with a trailing newline is an error",
        {"conversation_id": "c1", "end_user_id": "u\n"},
    ),
    ("a user id of 257 characters", {"conversation_id": "c1", "end_user_id": "u" * 257}),
]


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


def _error_argument(exc: Exception) -> str:
    """The name of the invalid argument: the message of the SDK starts with it."""
    return str(exc).split(" ", 1)[0].rstrip(":")


def _pipeline_expected(entries: dict[str, str], args: Json) -> Json:
    ctx = context.get_current()
    for key, value in entries.items():
        ctx = baggage.set_baggage(key, value, ctx)
    token = context.attach(ctx)
    try:
        with pipeline(**args):
            result = baggage.get_all()
    except ValueError as exc:
        return {"error": _error_argument(exc)}
    finally:
        context.detach(token)
    return {"baggage": {k: str(v) for k, v in sorted(result.items())}}


# `propagate` defaults to false: the marks are process-local and the baggage is empty. The cases
# above are the baggage cases, so they run with `propagate: true`; the default has its own cases.
_DEFAULT_CONVERSATION_CASES: list[tuple[str, Json]] = [
    (
        "default: nothing in the baggage, the end user included",
        {"conversation_id": "c1", "end_user_id": "u1", "title": "Alta de empleado"},
    ),
]
_DEFAULT_PIPELINE_CASES: list[tuple[str, dict[str, str], Json]] = [
    ("default: nothing in the baggage", {}, {"pipeline_id": "run-1", "name": "crm-sync"}),
    (
        "default: the pipeline keys of the baggage outside leave it inside the block",
        {"ctxflow.pipeline.id": "outer", "ctxflow.pipeline.name": "outer-job", "tenant": "acme"},
        {"pipeline_id": "run-2"},
    ),
]


def _propagated(cases: list[tuple[str, Json]]) -> list[tuple[str, Json]]:
    return [(name, {**args, "propagate": True}) for name, args in cases]


def _propagated_pipelines(
    cases: list[tuple[str, dict[str, str], Json]],
) -> list[tuple[str, dict[str, str], Json]]:
    return [(name, entries, {**args, "propagate": True}) for name, entries, args in cases]


def identity_vectors() -> Json:
    """Span attributes of every baggage case, and the baggage `conversation()` sets."""
    return {
        "notes": [
            "`cases`: the baggage entries in the context a span starts in (all values are "
            "strings, as on the wire) -> the identity attributes of the span. `warnings` lists "
            "the baggage keys the SDK warns about (one warning per key and process: the "
            "vector has one span per case).",
            "Length is in Unicode code points, not bytes or UTF-16 units.",
            "Only the keys marked `baggage` in the registry are copied: `ctxflow.conversation.id`, "
            "`ctxflow.end_user.id` and the `ctxflow.pipeline.*` keys, all strings. The names of "
            "other conventions (`gen_ai.conversation.id`, `session.id`, `user.id`, `ctxflow.turn`) "
            "are not copied.",
            "`conversation`: the arguments of the `conversation()` helper -> the baggage it sets "
            "(values as strings), or `error`: the argument that is invalid. Unlike the span side, "
            "the helper rejects bad values (it fails where the app writes them). The helper opens "
            "no span: it only sets marks.",
            "`pipeline`: the baggage of the context `pipeline()` is called in, its arguments "
            "(`pipeline_id`, `name`, `parent`; an absent key is not passed) -> the whole baggage "
            "inside the block, or `error`: the argument that is invalid. The parent is `parent` "
            "if given, else the pipeline id outside when it is another one, else none (a "
            "`ctxflow.pipeline.parent_id` left in the baggage is removed). The same id as the one "
            "outside reopens that pipeline and keeps its parent and name unless passed; the name "
            "is not inherited by another id. The pipeline keys are baggage, so they are copied to "
            "the spans like the identity keys (`cases`). `pipeline()` without a step opens no "
            "span either.",
        ],
        "cases": [
            {
                "name": name,
                "baggage": entries,
                "expected": _identity_expected(entries),
            }
            for name, entries in IDENTITY_CASES
        ],
        "conversation": [
            {
                "name": name,
                "args": args,
                "expected": _conversation_expected(args),
            }
            for name, args in _propagated(CONVERSATION_CASES) + _DEFAULT_CONVERSATION_CASES
        ],
        "pipeline": [
            {
                "name": name,
                "baggage": entries,
                "args": args,
                "expected": _pipeline_expected(entries, args),
            }
            for name, entries, args in _propagated_pipelines(PIPELINE_CASES)
            + _DEFAULT_PIPELINE_CASES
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
        "a title of 257 characters is kept",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1"], "title": "t" * (_MAX + 1)},
    ),
    (
        "256 astral characters are kept",
        {"kind": "api", "source": "GET /customers/{id}", "ids": ["1"], "title": _ASTRAL * _MAX},
    ),
    (
        "257 astral characters are kept",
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
            "is trimmed and left out if nothing remains.",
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


# --- source-modified-at.json ------------------------------------------------------------------

_MOMENT = "2026-03-04T05:06:07"
SOURCE_MODIFIED_AT_CASES: list[tuple[str, Any]] = [
    ("UTC", f"{_MOMENT}Z"),
    ("positive offset", f"{_MOMENT}+02:00"),
    ("negative offset", f"{_MOMENT}-05:30"),
    ("negative zero offset", f"{_MOMENT}-00:00"),
    ("largest offset", f"{_MOMENT}+23:59"),
    ("fraction of one digit", f"{_MOMENT}.5Z"),
    ("fraction of nine digits", f"{_MOMENT}.123456789+01:00"),
    ("lower case is upper-cased", "2026-03-04t05:06:07z"),
    ("surrounding white space is trimmed", f" \t\r\n{_MOMENT}Z \n"),
    ("surrounding Unicode white space is trimmed", f"\u00a0\u3000{_MOMENT}Z\u2003"),
    ("a byte order mark is not white space", f"\ufeff{_MOMENT}Z"),
    ("leap day of a leap year", "2024-02-29T00:00:00Z"),
    ("first year", "0001-01-01T00:00:00Z"),
    ("last moment of the last year", "9999-12-31T23:59:59Z"),
    ("year zero", "0000-01-01T00:00:00Z"),
    ("30 February", "2026-02-30T00:00:00Z"),
    ("29 February of a common year", "2025-02-29T00:00:00Z"),
    ("29 February of a common century", "1900-02-29T00:00:00Z"),
    ("31 April", "2026-04-31T00:00:00Z"),
    ("month 13", "2026-13-01T00:00:00Z"),
    ("month 00", "2026-00-01T00:00:00Z"),
    ("day 00", "2026-01-00T00:00:00Z"),
    ("leap second", "2016-12-31T23:59:60Z"),
    ("hour 24", "2026-03-04T24:00:00Z"),
    ("minute 60", "2026-03-04T05:60:00Z"),
    ("offset minutes 60", f"{_MOMENT}+01:60"),
    ("offset of 24 hours", f"{_MOMENT}+24:00"),
    ("no offset", _MOMENT),
    ("date only", "2026-03-04"),
    ("space instead of T", "2026-03-04 05:06:07Z"),
    ("no seconds", "2026-03-04T05:06Z"),
    ("empty fraction", f"{_MOMENT}.Z"),
    ("comma fraction", f"{_MOMENT},5Z"),
    ("offset without colon", f"{_MOMENT}+0200"),
    ("offset of hours only", f"{_MOMENT}+02"),
    ("offset with seconds", f"{_MOMENT}+01:00:30"),
    ("zone name", f"{_MOMENT} UTC"),
    ("text after the offset", f"{_MOMENT}Z trailing"),
    ("two moments on two lines", f"{_MOMENT}Z\n{_MOMENT}Z"),
    ("basic format", "20260304T050607Z"),
    ("two-digit year", "26-03-04T05:06:07Z"),
    ("digits that are not ASCII", "\uff12\uff10\uff12\uff16-03-04T05:06:07Z"),
    ("free text", "yesterday"),
    ("empty text", ""),
    ("white space only", "   "),
    ("null is not known", None),
    ("boolean true", True),
    ("boolean false", False),
    ("integer", 1772600767),
    ("zero", 0),
    ("number with a fraction", 1.5),
    ("list", [f"{_MOMENT}Z"]),
    ("empty list", []),
    ("object", {"value": f"{_MOMENT}Z"}),
]


class _Count(logging.Handler):
    """Counts the warnings."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


def _source_modified_at_expected(value: Any) -> Json:
    """The attributes of `value` in a process that has not warned yet, and whether it warns."""
    handler = _Count()
    logger = logging.getLogger(ingest_common.__name__)
    ingest_common._warned.clear()
    logger.addHandler(handler)
    try:
        attributes = source_modified_at_attributes(value)
    finally:
        logger.removeHandler(handler)
    return {"attributes": attributes, "warns": handler.count > 0}


def source_modified_at_vectors() -> Json:
    """The attribute and the warning of every `source_modified_at_attributes()` case."""
    return {
        "notes": [
            "`value`: the argument of `source_modified_at_attributes(value)`. "
            "`expected.attributes`: what it returns. `expected.warns`: whether it logs a warning, "
            "in a process that has not warned yet (the warning is logged once per process).",
            "A string is trimmed and upper-cased, and must then be an RFC 3339 date-time with "
            "offset that exists. `null` is not known: no attribute and no warning. Any other "
            "value gives no attribute and a warning, never an error.",
            "Native dates are not JSON: each SDK tests them itself.",
        ],
        "cases": [
            {"name": name, "value": value, "expected": _source_modified_at_expected(value)}
            for name, value in SOURCE_MODIFIED_AT_CASES
        ],
    }


# --- plain-value.json and step.json ---------------------------------------------------------

# A value in a vector is JSON: text, an integer, a boolean, null, a list or an object stay as they
# are; bytes are `{"bytes_hex": ...}` and an artifact is `{"artifact": {"kind", "id", "hash"?}}`.
# A decimal with an integral value (1.0) is never a case: JavaScript reads it as the integer 1.
INT64_MIN = -(2**63)


def _bytes(data: bytes) -> Json:
    return {"bytes_hex": data.hex()}


def _artifact(kind: str, id_: str | int, hash_: str | None = None) -> Json:
    return {"artifact": {"kind": kind, "id": id_, **({} if hash_ is None else {"hash": hash_})}}


def _fields(raw: object) -> dict[str, object]:
    """The entries of a JSON object, or an error."""
    if not isinstance(raw, dict):
        raise ValueError(f"expected a JSON object, got {raw!r}")
    return {str(k): v for k, v in raw.items()}


def _decode_artifact(raw: object) -> Artifact:
    """An artifact of a vector: `{kind, id, hash?}`."""
    fields = _fields(raw)
    # A kind, id or hash of the wrong type is a deliberate case: `artifact()` must reject it.
    return artifact(
        cast("str", fields["kind"]),
        cast("str | int", fields["id"]),
        cast("str | None", fields.get("hash")),
    )


def _decode(raw: object) -> PlainValue | Artifact:
    """A value of a vector as the SDK takes it: bytes and artifacts are wrapped in the file."""
    if isinstance(raw, dict):
        fields = _fields(raw)
        if set(fields) == {"bytes_hex"}:
            hex_ = fields["bytes_hex"]
            if not isinstance(hex_, str):
                raise ValueError("bytes_hex must be text")
            return bytes.fromhex(hex_)
        if set(fields) == {"artifact"}:
            return _decode_artifact(fields["artifact"])
    # Any other JSON value (a boolean, a decimal, null, a list) is a deliberate case: the SDK
    # must reject it, so it goes in as it is.
    return cast("PlainValue | Artifact", raw)


def _decode_list(raw: object) -> list[PlainValue | Artifact] | None:
    """A list of values, or `None` when absent."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("expected a list of values")
    return [_decode(v) for v in raw]


_LONG_WORDS = "word " * 60  # 300 characters, 299 once normalized
PLAIN_VALUE_CASES: list[tuple[str, Any]] = [
    ("short text is its own id", "hello"),
    ("text is kept as it is: no trim, no case change", "  Mixed Case  "),
    ("text of only spaces is its own id when it is short", "   "),
    ("unicode text", "usuario-ñ-你好"),
    ("text of exactly 256 characters", "a" * _MAX),
    ("text of 257 characters is its content hash", "a" * (_MAX + 1)),
    ("256 astral characters count as 256", _ASTRAL * _MAX),
    ("257 astral characters are over the limit", _ASTRAL * (_MAX + 1)),
    ("long text is hashed once normalized (whitespace runs, trim)", _LONG_WORDS),
    ("long text of only spaces has nothing to hash: an error", " " * (_MAX + 1)),
    ("empty text is an error", ""),
    ("an integer is its digits", 42),
    ("zero", 0),
    ("a negative integer", -7),
    ("an integer beyond 2**53 keeps its digits", SAFE_INT_MAX + 2),
    ("the int64 maximum", INT64_MAX),
    ("the int64 minimum", INT64_MIN),
    ("bytes are their source hash", _bytes(b"hello world")),
    ("one byte", _bytes(b"\x00")),
    ("bytes that are not UTF-8", _bytes(b"\xff\xfe\x00")),
    ("empty bytes are an error", _bytes(b"")),
    ("a boolean is an error", True),
    ("false is an error too", False),
    ("a decimal is an error", 1.5),
    ("null is an error", None),
    ("a list is an error", ["a"]),
    ("an object is an error", {"id": "a"}),
    ("an artifact keeps its id", _artifact("chunk", "c1", "h1")),
    ("an artifact with an integer id", _artifact("doc", 7)),
]
# Cases with an integer an `int` of PHP cannot hold: a JSON reader there gets text, not a number.
BEYOND_INT64_CASES: list[tuple[str, Any]] = [
    ("an integer above the int64 maximum is an error", INT64_MAX + 1),
    ("an integer below the int64 minimum is an error", INT64_MIN - 1),
]

ARTIFACT_CASES: list[tuple[str, Json]] = [
    ("kind, id and hash", {"kind": "chunk", "id": "c1", "hash": "h1"}),
    ("no hash", {"kind": "document", "id": "d1"}),
    ("null hash", {"kind": "document", "id": "d1", "hash": None}),
    ("an integer id is its digits", {"kind": "record", "id": 1003}),
    ("an id as it is: no trim", {"kind": "document", "id": " d 1 "}),
    ("kind with dots, dashes and digits", {"kind": "a1._-z", "id": "x"}),
    ("kind of 64 characters", {"kind": "k" * 64, "id": "x"}),
    ("an id of exactly 1024 characters", {"kind": "doc", "id": "i" * 1024}),
    ("1024 astral characters", {"kind": "doc", "id": _ASTRAL * 1024}),
    ("a hash of exactly 256 characters", {"kind": "doc", "id": "d", "hash": "h" * _MAX}),
    ("kind in capitals is an error", {"kind": "Chunk", "id": "c1"}),
    ("kind that starts with a digit is an error", {"kind": "1chunk", "id": "c1"}),
    ("empty kind is an error", {"kind": "", "id": "c1"}),
    ("kind of 65 characters is an error", {"kind": "k" * 65, "id": "x"}),
    ("empty id is an error", {"kind": "doc", "id": ""}),
    ("an id of 1025 characters is kept", {"kind": "doc", "id": "i" * 1025}),
    ("1025 astral characters are kept", {"kind": "doc", "id": _ASTRAL * 1025}),
    ("a boolean id is an error", {"kind": "doc", "id": True}),
    ("a decimal id is an error", {"kind": "doc", "id": 1.5}),
    ("empty hash is an error", {"kind": "doc", "id": "d", "hash": ""}),
    ("a hash of 257 characters is kept", {"kind": "doc", "id": "d", "hash": "h" * (_MAX + 1)}),
    ("a hash that is not text is an error", {"kind": "doc", "id": "d", "hash": 7}),
]
BEYOND_INT64_ARTIFACT_CASES: list[tuple[str, Json]] = [
    ("an integer id above the int64 maximum is an error", {"kind": "doc", "id": INT64_MAX + 1}),
]


def _plain_expected(value: Any) -> Json:
    try:
        id_, basis = plain_value_id(_decode(value))
    except (ValueError, TypeError) as exc:
        return {"error": _error_argument(exc)}
    return {"id": id_, "basis": str(basis)}


def _artifact_expected(args: Json) -> Json:
    try:
        made = _decode_artifact(args)
    except (ValueError, TypeError) as exc:
        return {"error": _error_argument(exc)}
    return {"kind": made.kind, "id": made.id, "hash": made.hash}


def plain_value_vectors() -> Json:
    """The id and basis of every plain value case, and the artifacts of `artifact()`."""
    return {
        "algorithm": "text of at most 256 characters, or an integer: its own id (`value`); longer "
        "text: the content hash (sha256 of the normalized text); bytes: the source hash (sha256 "
        "of the bytes); both are `value_hash`",
        "notes": [
            '`value` is a JSON value as the helper takes it. Bytes are `{"bytes_hex": ...}` '
            'and an artifact is `{"artifact": {"kind", "id", "hash"?}}`; any other '
            "object, a list, a boolean, a decimal and null are values the helper rejects. "
            "`expected` is `{id, basis}` or `{error}`: the name of the argument that is invalid "
            "(`value`), as the message of the SDK starts with it.",
            "Length is in Unicode code points. Text of up to 256 characters is its own id, "
            "without trim or change of case. Longer text is identified by `content_hash`, so it "
            "joins `ctxflow.chunks.text_hashes` and `ctxflow.retrieval.item_hashes`; it never "
            "joins another step by id, only by hash. Bytes are identified by `source_hash`, so "
            "they join `ctxflow.source_hash`. To treat a text as a document, pass its bytes.",
            "A JSON reader MUST decode integers beyond 2^53 without loss (JavaScript: a `BigInt` "
            "reviver). A case with `beyond_int64: true` has an integer an `int` of PHP cannot "
            "hold (a reader there gets text): PHP skips it.",
            "`artifact`: the arguments of `artifact(kind, id, hash)` -> `{kind, id, hash}` (the "
            "id as text, `hash` null when absent), or `{error}`: the argument that is invalid.",
        ],
        "cases": [
            {"name": name, "value": value, "expected": _plain_expected(value)}
            for name, value in PLAIN_VALUE_CASES
        ]
        + [
            {"name": name, "beyond_int64": True, "value": value, "expected": _plain_expected(value)}
            for name, value in BEYOND_INT64_CASES
        ],
        "artifact": [
            {"name": name, "args": args, "expected": _artifact_expected(args)}
            for name, args in ARTIFACT_CASES
        ]
        + [
            {
                "name": name,
                "beyond_int64": True,
                "args": args,
                "expected": _artifact_expected(args),
            }
            for name, args in BEYOND_INT64_ARTIFACT_CASES
        ],
    }


def _chunks(*ids: str) -> list[Json]:
    return [_artifact("chunk", i) for i in ids]


def _out(value: Any, derived_from: list[Any] | None = None) -> Json:
    return (
        {"value": value} if derived_from is None else {"value": value, "derived_from": derived_from}
    )


STEP_CASES: list[tuple[str, Json]] = [
    ("a step with no inputs and no outputs", {"name": "noop"}),
    (
        "split one to many: the default derivation writes nothing",
        {
            "name": "split",
            "inputs": [_artifact("document", "d1", "v1")],
            "outputs": [_out(c) for c in _chunks("c1", "c2", "c3")],
        },
    ),
    (
        "merge many to one",
        {
            "name": "merge",
            "inputs": _chunks("c1", "c2", "c3"),
            "outputs": [_out(_artifact("document", "d1", "v2"))],
        },
    ),
    (
        "embed in pairs: each output derives from its own input",
        {
            "name": "embed",
            "inputs": _chunks("c1", "c2", "c3"),
            "outputs": [_out(c, [c]) for c in _chunks("c1", "c2", "c3")],
        },
    ),
    (
        "dedup: an input that no explicit derivation names has no output",
        {
            "name": "dedup",
            "inputs": _chunks("c1", "c2", "c3"),
            "outputs": [
                _out(_artifact("chunk", "k1"), [_chunks("c1")[0]]),
                _out(_artifact("chunk", "k3"), [_chunks("c3")[0]]),
            ],
        },
    ),
    (
        "an output that is also an input",
        {"name": "touch", "inputs": ["a", "b"], "outputs": [_out("a")]},
    ),
    (
        "outputs of one input and of several",
        {
            "name": "mixed",
            "inputs": ["a", "b", "c"],
            "outputs": [_out("x", ["a", "b"]), _out("y"), _out("z", ["c"])],
        },
    ),
    ("an input repeated keeps its first position", {"name": "dup", "inputs": ["a", "b", "a"]}),
    (
        "a text and an integer with the same digits are one input",
        {"name": "dup", "inputs": ["5", 5, "6"]},
    ),
    (
        "an input repeated with another hash is an error",
        {"name": "dup", "inputs": [_artifact("doc", "d", "h1"), _artifact("doc", "d", "h2")]},
    ),
    (
        "an input repeated with and without a hash is an error",
        {"name": "dup", "inputs": [_artifact("doc", "d", "h1"), _artifact("doc", "d")]},
    ),
    (
        "an output repeated joins its derivations, in order of first appearance",
        {
            "name": "union",
            "inputs": ["a", "b", "c"],
            "outputs": [_out("o", ["b"]), _out("o", ["a", "b"]), _out("p", ["c"])],
        },
    ),
    (
        "an output repeated with the default derivation derives from all",
        {"name": "union", "inputs": ["a", "b"], "outputs": [_out("o", ["a"]), _out("o")]},
    ),
    (
        "an output repeated with another hash is an error",
        {
            "name": "union",
            "inputs": ["a"],
            "outputs": [_out(_artifact("doc", "d", "h1")), _out(_artifact("doc", "d", "h2"))],
        },
    ),
    (
        "derived_from that is not an input is an error",
        {"name": "bad", "inputs": ["a"], "outputs": [_out("o", ["z"])]},
    ),
    (
        "derived_from with no inputs at all is an error",
        {"name": "bad", "outputs": [_out("o", ["a"])]},
    ),
    (
        "an empty derived_from is an error",
        {"name": "bad", "inputs": ["a"], "outputs": [_out("o", [])]},
    ),
    (
        "a derived_from entry that is no value is an error",
        {"name": "bad", "inputs": ["a"], "outputs": [_out("o", [True])]},
    ),
    (
        "kinds and hashes are left out when every one is empty",
        {"name": "plain", "inputs": ["a", 7], "outputs": [_out("b")]},
    ),
    (
        "kinds and hashes keep their position when some are empty",
        {
            "name": "partial",
            "inputs": ["a", _artifact("chunk", "c1", "h1"), _artifact("chunk", "c2")],
            "outputs": [_out(_artifact("chunk", "c3", "h3")), _out("b")],
        },
    ),
    (
        "long text and bytes are identified by their hash",
        {
            "name": "ocr",
            "inputs": [_bytes(b"%PDF-1.7 a scanned page")],
            "outputs": [_out("t" * (_MAX + 1))],
        },
    ),
    ("attempt", {"name": "ocr", "attempt": 2}),
    ("attempt 1", {"name": "ocr", "attempt": 1}),
    ("attempt 0 is an error", {"name": "ocr", "attempt": 0}),
    ("a negative attempt is an error", {"name": "ocr", "attempt": -1}),
    ("a boolean attempt is an error", {"name": "ocr", "attempt": True}),
    ("a text attempt is an error", {"name": "ocr", "attempt": "1"}),
    ("a decimal attempt is an error", {"name": "ocr", "attempt": 1.5}),
    ("the largest attempt every SDK takes (2**53 - 1)", {"name": "ocr", "attempt": SAFE_INT_MAX}),
    ("an attempt above int64 is an error", {"name": "ocr", "attempt": INT64_MAX + 1}),
    ("an empty name is an error", {"name": ""}),
    ("a name with surrounding space is an error", {"name": " ocr"}),
    ("a name of 257 characters", {"name": "n" * (_MAX + 1)}),
    ("a name of 256 astral characters", {"name": _ASTRAL * _MAX}),
    ("inputs that are text and not a list are an error", {"name": "bad", "inputs": "abc"}),
    ("an input that is a boolean is an error", {"name": "bad", "inputs": [True]}),
    ("an empty input is an error", {"name": "bad", "inputs": [""]}),
    ("an output that is null is an error", {"name": "bad", "outputs": [_out(None)]}),
    ("an empty output is an error", {"name": "bad", "outputs": [_out("")]}),
    (
        "max_items: inputs over the limit are left out and the step says so",
        {"name": "cut", "max_items": 3, "inputs": ["a", "b", "c", "d", "e"]},
    ),
    (
        "max_items: the limit exactly is not a cut",
        {
            "name": "cut",
            "max_items": 3,
            "inputs": ["a", "b", "c"],
            "outputs": [_out("x"), _out("y"), _out("z")],
        },
    ),
    (
        "max_items: outputs over the limit are left out and the step says so",
        {"name": "cut", "max_items": 3, "outputs": [_out(c) for c in "abcde"]},
    ),
    (
        "max_items: an output whose derivation does not fit is left out whole, and so are the next",
        {
            "name": "cut",
            "max_items": 3,
            "inputs": ["a", "b", "c"],
            "outputs": [_out("x", ["a", "b"]), _out("y", ["a", "b"]), _out("z", ["c"])],
        },
    ),
    (
        "max_items: derivation exactly at the limit",
        {
            "name": "cut",
            "max_items": 3,
            "inputs": ["a", "b", "c"],
            "outputs": [_out("x", ["a", "b"]), _out("y", ["c"])],
        },
    ),
    (
        "max_items: an output that derives from an input that was left out is left out",
        {
            "name": "cut",
            "max_items": 3,
            "inputs": ["a", "b", "c", "d"],
            "outputs": [_out("x", ["a"]), _out("y", ["d"])],
        },
    ),
    ("max_items 0 is an error", {"name": "cut", "max_items": 0}),
    ("max_items above 10000", {"name": "cut", "max_items": 10001, "inputs": ["a"]}),
    ("max_items of 10000", {"name": "cut", "max_items": 10000, "inputs": ["a"]}),
]


def _step_expected(args: Json) -> Json:
    try:
        attributes = step_attributes(
            args["name"],
            [_decode(v) for v in args["inputs"]]
            if isinstance(args.get("inputs"), list)
            else args.get("inputs", []),
            [
                (_decode(o["value"]), _decode_list(o.get("derived_from")))
                for o in args.get("outputs", [])
            ],
            attempt=args.get("attempt"),
            max_items=args.get("max_items"),
        )
    except (ValueError, TypeError) as exc:
        return {"error": _error_argument(exc)}
    return {"attributes": dict(sorted(attributes.items()))}


def step_vectors() -> Json:
    """The C8 attributes of every `step_attributes()` case."""
    return {
        "notes": [
            "`args`: the arguments of `step_attributes(name, inputs, outputs, attempt, "
            "max_items)`; an absent key is not passed. `inputs` is a list of values (see "
            "`plain-value.json`); `outputs` is a list of `{value, derived_from?}`, where "
            "`derived_from` is a list of values that are inputs of the step (absent: every "
            "input). `expected` is `{attributes}` or `{error}`: the name of the argument that is "
            "invalid (`name`, `attempt`, `inputs`, `value` for an output, `derived_from`, "
            "`max_items`).",
            "Lists are parallel: position i of `*_ids`, `*_kinds`, `*_hashes` and `*_basis` is "
            "the same artifact. `*_ids` and `*_basis` are written when the list is not empty; "
            "`*_kinds` and `*_hashes` only when one entry has a value (an empty string is none). "
            "`ctxflow.step.output_derived_counts` and `output_derived_from` (indexes of the "
            "inputs, from 0, concatenated in the order of the outputs) are written only when an "
            "output names its inputs; a count of 0 is every input.",
            "Inside a step an artifact is its `(kind, id)`; a plain value has the empty kind. A "
            "repeated input keeps its first position (another hash is an error). A repeated "
            "output joins its derivation to the first one. An input is dropped only if some output "
            "has an explicit derivation and no output, explicit or by default, covers it; the "
            "receiver computes it. With `ctxflow.step.truncated` true it MUST NOT infer dropped "
            "inputs.",
            "The lists are whole. A list over `max_items`, if the caller gives one, is cut: "
            "the entries after the "
            "limit are left out and `ctxflow.step.truncated` is true. An output whose whole "
            "derivation does not fit, or that derives from an input that was left out, is left "
            "out with every output after it: a derivation is never written in part.",
            "A JSON reader MUST decode integers beyond 2^53 without loss.",
        ],
        "cases": [
            {"name": name, "args": args, "expected": _step_expected(args)}
            for name, args in STEP_CASES
        ],
    }


# --- prompt.json -----------------------------------------------------------------------------
# Nothing here imports the SDK: an expected value that came from the code under test would prove
# nothing. A few buckets were also checked by hand, for example:
# `printf %s 'r7k2:user-1' | sha256sum`, first 8 hex digits as a number, modulo 100.


def _prompt_bucket(seed: str, key: str) -> int:
    """The bucket (0 to 99) of a key: first 4 bytes, big endian, of SHA-256 of `seed:key`."""
    text = re.sub("[\ud800-\udfff]", "\ufffd", f"{seed}:{key}")  # one for each lone surrogate
    digest = hashlib.sha256(text.encode()).digest()
    return int.from_bytes(digest[:4], "big", signed=False) % 100


def _prompt_version(bucket: int, weights: list[tuple[int, int]]) -> int:
    """The first version, ascending, whose running sum of weights is greater than the bucket."""
    total = 0
    for version, weight in sorted(weights):
        total += weight
        if total > bucket:
            return version
    raise ValueError("the weights do not reach the bucket")


def _prompt_key(seed: str, bucket: int) -> str:
    """The first key `user-<i>` that falls in `bucket` with `seed`."""
    return next(f"user-{i}" for i in range(100_000) if _prompt_bucket(seed, f"user-{i}") == bucket)


def _assignment(name: str, key: str, weights: list[tuple[int, int]], seed: str = "r7k2") -> Json:
    bucket = _prompt_bucket(seed, key)
    return {
        "name": name,
        "seed": seed,
        "key": key,
        "variants": [{"version": v, "weight": w} for v, w in weights],
        "bucket": bucket,
        "version": _prompt_version(bucket, weights),
    }


def _prompt_assignments() -> list[Json]:
    """Edges of the running sum, then keys of several alphabets."""
    edges: list[tuple[str, list[tuple[int, int]], list[int]]] = [
        ("50/50", [(12, 50), (13, 50)], [0, 49, 50, 99]),
        ("1/99", [(1, 1), (2, 99)], [0, 1, 99]),
        ("99/1", [(1, 99), (2, 1)], [0, 98, 99]),
        ("10/20/70", [(3, 10), (7, 20), (12, 70)], [0, 9, 10, 29, 30, 99]),
    ]
    cases = [
        _assignment(f"{label}, bucket {bucket}", _prompt_key("r7k2", bucket), weights)
        for label, weights, buckets in edges
        for bucket in buckets
    ]
    spread = [(v, 10) for v in range(1, 11)]
    keys = [
        ("ascii", "conv-42"),
        ("precomposed accent", "andr\u00e9"),
        ("the same word decomposed: no normalization", "andre\u0301"),
        ("cjk", "\u4f1a\u8a71-7"),
        ("astral characters", "\U0001f600\U0001f680"),
        ("a colon and inner spaces", "tenant: 7 : user"),
        ("256 characters", "k" * 256),
    ]
    cases += [_assignment(f"ten variants, {label}", key, spread) for label, key in keys]
    cases.append(_assignment("unicode seed", "conv-42", spread, seed="s\u00e9ed-\u6f22"))
    cases.append(_assignment("one variant", "anyone", [(5, 100)]))
    cases.append(
        _assignment("listed out of order: walked ascending", "user-1", [(9, 30), (2, 30), (4, 40)])
    )
    return cases


def _prompt_surrogates() -> list[Json]:
    """Keys that are not valid Unicode. A group apart: some JSON readers refuse the escapes."""
    spread = [(v, 10) for v in range(1, 11)]
    return [
        _assignment("a lone surrogate is U+FFFD", "job-0\ud800", spread),
        _assignment("each lone surrogate is one U+FFFD", "job-0\udc00\ud800", spread),
    ]


def _rendered(name: str, text: str, variables: dict[str, object], rendered: str) -> Json:
    return {"name": name, "text": text, "variables": variables, "expected": {"rendered": rendered}}


def _unrendered(
    name: str, text: str, variables: dict[str, object], error: str, variable: str
) -> Json:
    expected = {"error": error, "variable": variable}
    return {"name": name, "text": text, "variables": variables, "expected": expected}


_BRACES = (
    "{a} {{1a}} {{a-b}} {{a b}} {{}} {{ }} {{a.b}} {{\u00e9}} {{a!}} {{\na\n}} {{\u00a0a}} "
    "{ {a} } {{a} {a}} {{a a}}"
)
_REGEX_TEXT = r"(.*)+ [a-z]? ^$ | \d \1 \g<0> $1 $& %s %(a)s"

PROMPT_TEXT_CASES: list[Json] = [
    _rendered("no variables", "Hello.", {}, "Hello."),
    _rendered("one variable", "Hi {{who}}.", {"who": "Ada"}, "Hi Ada."),
    _rendered("spaces inside the braces", "[{{  who  }}]", {"who": "Ada"}, "[Ada]"),
    _rendered("tabs inside the braces", "[{{\twho \t}}]", {"who": "Ada"}, "[Ada]"),
    _rendered("repeated and adjacent", "{{a}}{{b}}-{{a}}", {"a": "1", "b": "2"}, "12-1"),
    _rendered(
        "underscore, digits and capitals",
        "{{_x}} {{A1}} {{b_2}}",
        {"_x": "x", "A1": "y", "b_2": "z"},
        "x y z",
    ),
    _rendered("a variable named self", "{{self}}", {"self": "me"}, "me"),
    _rendered("a variable named name", "{{name}}", {"name": "n"}, "n"),
    _rendered("one pass", "{{a}} {{b}}", {"a": "{{b}}", "b": "B"}, "{{b}} B"),
    _rendered("one pass, a value that names no argument", "{{a}}", {"a": "{{zz}}"}, "{{zz}}"),
    _rendered("an empty value", "<{{a}}>", {"a": ""}, "<>"),
    _rendered("an extra argument is ignored", "{{a}}", {"a": "1", "unused": "2"}, "1"),
    _rendered("other braces stay", _BRACES, {"a": "X"}, _BRACES),
    _rendered("unclosed braces stay", "{{a and a}} {{", {"a": "X"}, "{{a and a}} {{"),
    _rendered("a variable inside one more pair of braces", "{{{a}}}", {"a": "X"}, "{X}"),
    _rendered(
        "regex characters in the text", _REGEX_TEXT + " {{a}}", {"a": "X"}, _REGEX_TEXT + " X"
    ),
    _rendered("regex characters in the value", "<{{a}}>", {"a": _REGEX_TEXT}, f"<{_REGEX_TEXT}>"),
    _rendered(
        "unicode around and inside",
        "\u00e9\U0001f600 {{a}}",
        {"a": "\u6f22"},
        "\u00e9\U0001f600 \u6f22",
    ),
    _rendered("line ends are kept", "a\r\n{{a}}\n\n", {"a": "b"}, "a\r\nb\n\n"),
    _unrendered(
        "a missing variable", "{{here}} {{gone_var}}", {"here": "1"}, "missing", "gone_var"
    ),
    *(
        _unrendered(f"{name} without a value is missing", "{{" + name + "}}", {}, "missing", name)
        for name in ("constructor", "toString", "__proto__")
    ),
    _unrendered("names are case sensitive", "{{Country}}", {"country": "es"}, "missing", "Country"),
    _unrendered("a number is not text", "{{amount}}", {"amount": 5}, "type", "amount"),
    _unrendered("null is not text", "{{amount}}", {"amount": None}, "type", "amount"),
    _unrendered("a boolean is not text", "{{amount}}", {"amount": True}, "type", "amount"),
    _unrendered("a list is not text", "{{amount}}", {"amount": ["a"]}, "type", "amount"),
]


def _argument(name: str, args: Json, error: str | None) -> Json:
    expected: Json = {"accepted": True} if error is None else {"error": error}
    return {"name": name, "args": args, "expected": expected}


def _prompt_arguments() -> list[Json]:
    """Arguments of `prompt(...)`. Every case has a fallback unless the fallback is the subject."""

    def named(label: str, name: object, error: str | None = "name") -> Json:
        return _argument(label, {"name": name, "fallback": "f"}, error)

    def keyed(label: str, key: object, error: str | None = "key") -> Json:
        return _argument(label, {"name": "p", "key": key, "fallback": "f"}, error)

    return [
        named("one letter", "a", None),
        named("one digit", "0", None),
        named("dots, dashes and underscores", "a.b_c-d", None),
        named("name of 128 characters", "n" * 128, None),
        named("empty name", ""),
        named("name of 129 characters", "n" * 129),
        named("capital letter", "Support"),
        named("leading dot", ".a"),
        named("leading dash", "-a"),
        named("leading underscore", "_a"),
        named("space", "a b"),
        named("slash", "a/b"),
        named("non ascii letter", "caf\u00e9"),
        named("trailing line end", "a\n"),
        named("name that is not text", 5),
        keyed("key of one character", "k", None),
        keyed("key of 256 characters", "k" * 256, None),
        keyed("key of 256 astral characters", "\U0001f600" * 256, None),
        keyed("empty key", ""),
        keyed("key of spaces", "  "),
        keyed("leading space in the key", " k"),
        keyed("trailing line end in the key", "k\n"),
        keyed("key of 257 characters", "k" * 257, None),
        keyed("key that is not text", 5),
        _argument("empty fallback", {"name": "p", "fallback": ""}, None),
        _argument("fallback that is not text", {"name": "p", "fallback": 5}, "fallback"),
    ]


def _answer(seed: object = "s", variants: object = None, **variant: object) -> str:
    """A download answer; `variant` changes the fields of its only variant."""
    only = {"version": 1, "weight": 100, "text": "server text", **variant}
    body = {"name": "p", "seed": seed, "variants": [only] if variants is None else variants}
    return json.dumps(body)


def _two(first: int, second: int, versions: tuple[int, int] = (1, 2)) -> str:
    return _answer(
        variants=[
            {"version": v, "weight": w, "text": "server text"}
            for v, w in zip(versions, (first, second), strict=True)
        ]
    )


def _without(field: str) -> str:
    body = json.loads(_answer())
    if field in body:
        del body[field]
    else:
        del body["variants"][0][field]
    return json.dumps(body)


def _body(name: str, body: str, accepted: bool = False, version: int = 1, **extra: object) -> Json:
    expected: Json = {"version": version, "text": "server text"} if accepted else {"refused": True}
    return {"name": name, "status": 200, "body": body, **extra, "expected": expected}


def _prompt_bodies() -> list[Json]:
    """Answers of the download: a refused one leaves the fallback."""
    other_name = json.dumps({**json.loads(_answer()), "name": "another-prompt"})
    other_fields = json.dumps({**json.loads(_answer()), "updatedAt": None, "tags": ["a"]})
    return [
        _body("the shape of the contract", _answer(), accepted=True),
        _body("the name is not compared", other_name, accepted=True),
        _body("no name", _without("name"), accepted=True),
        _body("other fields", _answer(extra={"a": 1}, label="x"), accepted=True),
        _body("other fields at the top", other_fields, accepted=True),
        _body("empty body", ""),
        _body("not JSON", "<html>oops</html>"),
        _body("cut JSON", _answer()[:-2]),
        _body("an array", "[" + _answer() + "]"),
        _body("a string", '"text"'),
        _body("null", "null"),
        _body("no seed", _without("seed")),
        _body("seed that is not text", _answer(seed=7)),
        _body("no variants field", _without("variants")),
        _body("no variants", _answer(variants=[])),
        _body("variants that are not a list", _answer(variants={"version": 1})),
        _body("a variant that is not an object", _answer(variants=[1])),
        _body("no version", _without("version")),
        _body("version 0", _answer(version=0)),
        _body("negative version", _answer(version=-1)),
        _body("version as text", _answer(version="1")),
        _body("fractional version", _answer(version=1.5)),
        _body("boolean version", _answer(version=True)),
        _body(
            "the highest version",
            _answer(version=2**31 - 1),
            accepted=True,
            version=2**31 - 1,
        ),
        _body("version over the highest", _answer(version=2**31)),
        _body("repeated version", _two(50, 50, versions=(1, 1))),
        _body("no weight", _without("weight")),
        _body("weight as text", _answer(weight="100")),
        _body("weight 0", _two(100, 0)),
        _body("weight 101", _answer(weight=101)),
        _body("negative weight", _two(101, -1)),
        _body("weights sum 99", _two(50, 49)),
        _body("weights sum 101", _two(50, 51)),
        _body("no text", _without("text")),
        _body("text that is not text", _answer(text=5)),
        _body("under 16 MiB", _answer(), accepted=True, padding_bytes=15 * 1024 * 1024),
        _body("over 16 MiB", _answer(), padding_bytes=17 * 1024 * 1024),
        _body("status 201", _answer()) | {"status": 201},
        _body("status 500", _answer()) | {"status": 500},
        _body("304 without a copy", "") | {"status": 304},
    ]


def prompt_vectors() -> Json:
    """Assignment, text, arguments and download answers of `prompt()`."""
    return {
        "algorithm": "n = first 4 bytes, big endian, unsigned, of SHA-256(UTF-8(seed:key)); "
        "bucket = n mod 100; the first variant, by ascending version, whose running sum of "
        "weights is greater than the bucket",
        "notes": [
            "Rules: docs/sdk-spec.md, section 4.11. The expected values are computed by a "
            "reference function in the generator that does not import any SDK.",
            "Every case goes through `prompt()`: `conformance/prompt_harness.py` serves the "
            "answers and plays the cases with a driver of each language.",
            "`assignment`: a download with `seed` and `variants` (in the order given), then "
            "`prompt(name, key=key)` gives `version`.",
            "`surrogates`: as `assignment`, with a `key` that holds lone surrogates (escaped in "
            "the file): each one is hashed as U+FFFD. PHP `json_decode` refuses such a document; "
            "its strings are bytes, where a lone surrogate is its three bytes `ED xx xx`.",
            "`text`: the only variant has `text`; `render(**variables)` gives `rendered`, or an "
            "error that names `variable`: `missing`, or `type` for a value that is not text.",
            "`arguments`: `prompt(**args)` is accepted, or raises an argument error that names "
            "`error`, also with a fallback.",
            "`bodies`: the answer `status` and `body` (followed by `padding_bytes` spaces) is "
            "accepted, or is a failed download (the block takes the fallback).",
        ],
        "assignment": _prompt_assignments(),
        "surrogates": _prompt_surrogates(),
        "text": PROMPT_TEXT_CASES,
        "arguments": _prompt_arguments(),
        "bodies": _prompt_bodies(),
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
    "plain-value.json": plain_value_vectors,
    "prompt.json": prompt_vectors,
    "source-hash.json": source_vectors,
    "source-modified-at.json": source_modified_at_vectors,
    "step.json": step_vectors,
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
        # A lone surrogate has no UTF-8 form: it stays an escape.
        text = re.sub("[\ud800-\udfff]", lambda m: f"\\u{ord(m[0]):04x}", text)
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
