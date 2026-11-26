"""Generate the usage conformance vectors shipped in `ctxflow-semconv`.

Usage: `python tools/usage_vectors_gen.py` writes the files to `conformance/` of the
`ctxflow_semconv` package; `--check` fails if the committed files differ from what the reference
implementation produces.

The vectors are language-neutral JSON: the Python SDK (`ctxflow_otel.usage`) passes them in pytest
and the collector processor (Go) runs the same files. The cases are written here; the expected
values are computed by the reference implementation, and were first checked against the edge
worker's original one (same results on every case and on a random fuzz). Once the worker is gone
the files are the source of truth: change a case only with a reason, never to make an
implementation pass.

Files:
- `usage-score.json`: `answer` + items -> score and `used` per item (`lexical-overlap-v1`).
- `usage-turns.json`: the spans of one turn (OTLP-like attributes) -> the usage of the turn.
- `source-hash.json`: document bytes -> keyed hash (`ctxflow.source_hash`).
- `chunk-id.json`: coordinates of a chunk -> its deterministic id (C2).
- `text-hash.json`: text -> normalized text and sha256 (chunk identity, both sides of the index).
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import sys
from pathlib import Path
from typing import Any

from ctxflow_otel.ingest.common import chunk_id
from ctxflow_otel.text import KEY_ID_INPUT, normalize_text, text_hash
from ctxflow_otel.usage.evaluate import evaluate_records, find_root
from ctxflow_otel.usage.extract import RawSpan, extract
from ctxflow_otel.usage.score import DEFAULT_THRESHOLD, METHOD, score_items

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "packages" / "semconv" / "src" / "ctxflow_semconv" / "conformance"
TRACE = "0af7651916cd43dd8448eb211c80319c"

Json = dict[str, Any]


def _words(n: int, prefix: str = "w") -> str:
    return " ".join(f"{prefix}{i}" for i in range(1, n + 1))


def _item(item_id: str, text: str) -> Json:
    return {"id": item_id, "text": text}


# --- usage-score.json -------------------------------------------------------------------------

_FOX = "The quick brown fox jumps over the lazy dog"
SCORE_CASES: list[Json] = [
    {
        "name": "partial overlap (6 of 7 three-grams)",
        "answer": _FOX,
        "items": [
            _item("near", "A tale: the quick brown fox jumps over the lazy cat in the yard."),
            _item("far", "Quarterly revenue grew by twelve percent in the northern region."),
        ],
    },
    {
        "name": "identical text",
        "answer": _FOX,
        "items": [_item("same", _FOX)],
    },
    {
        "name": "case, accents and punctuation do not matter",
        "answer": "Café Crème Brûlée: the RECIPE, step by step.",
        "items": [_item("plain", "cafe creme brulee the recipe step by step")],
    },
    {
        "name": "digits and separators split words",
        "answer": "pi is 3.14 and e is 2.71",
        "items": [_item("num", "Note: pi is 3 14 and e is 2 71 (approx).")],
    },
    {
        "name": "compatibility forms (ligature, full-width digits)",
        "answer": "open the \ufb01le number \uff11\uff12\uff13 now",
        "items": [_item("compat", "open the file number 123 now")],
    },
    {
        "name": "dotted capital I lowercases to i",
        "answer": "visit \u0130stanbul in spring",
        "items": [_item("istanbul", "visit istanbul in spring")],
    },
    {
        "name": "no latin letters or digits: no words, score 0",
        "answer": "你好世界 привет мир",
        "items": [_item("cjk", "你好世界 привет мир")],
    },
    {
        "name": "empty answer scores 0 everywhere",
        "answer": "",
        "items": [_item("a", "anything at all here")],
    },
    {
        "name": "punctuation-only answer scores 0",
        "answer": "?! ...",
        "items": [_item("a", "anything at all here")],
    },
    {
        "name": "empty item text scores 0",
        "answer": "some answer words here",
        "items": [_item("empty", "")],
    },
    {
        "name": "no items",
        "answer": "some answer words here",
        "items": [],
    },
    {
        "name": "answer of one word matches only an item that is exactly that word",
        "answer": "Yes",
        "items": [_item("exact", "yes"), _item("longer", "yes we can do that")],
    },
    {
        "name": "answer of three words is one three-gram",
        "answer": "red green blue",
        "items": [_item("hit", "a red green blue flag"), _item("miss", "red blue green")],
    },
    {
        "name": "item shorter than three words is one three-gram",
        "answer": "red green",
        "items": [_item("short", "red green"), _item("inside", "very red green flag")],
    },
    {
        "name": "repeated three-grams count once",
        "answer": "go go go go go",
        "items": [_item("rep", "go go go"), _item("other", "go go stop")],
    },
    {
        "name": "threshold: exactly at the threshold is used",
        "answer": "a1 b2 c3 d4 e5 f6",
        "items": [_item("half", "a1 b2 c3 d4 xx yy"), _item("three_quarters", "a1 b2 c3 d4 e5 yy")],
        "threshold": 0.5,
    },
    {
        "name": "threshold: default 0.2, one three-gram of five",
        "answer": "a1 b2 c3 d4 e5 f6 g7",
        "items": [_item("fifth", "a1 b2 c3 zz yy xx"), _item("none", "zz yy xx ww")],
    },
    {
        "name": "rounding: ties go to the even digit (1/32 and 3/32), not up",
        "answer": _words(34),
        "items": [
            _item("one32", "w1 w2 w3 zz"),
            _item("three32", "w1 w2 w3 w4 w5 xx"),
        ],
        "threshold": 0.03,
    },
    {
        "name": "score is rounded before it meets the threshold",
        "answer": _words(5003),  # 5001 three-grams, 1000 of them in the item: 0.19996
        "items": [_item("almost", _words(1002))],
        "threshold": 0.2,
    },
    {
        "name": "scores keep four decimals (one third)",
        "answer": "a1 b2 c3 d4 e5",
        "items": [_item("third", "a1 b2 c3 zz")],
        "threshold": 0.3,
    },
]


def score_vectors() -> Json:
    """Expected per-item scores of every score case, from the reference implementation."""
    cases = []
    for case in SCORE_CASES:
        threshold = float(case.get("threshold", DEFAULT_THRESHOLD))
        scored = score_items(
            case["answer"], [(i["id"], i["text"]) for i in case["items"]], threshold
        )
        cases.append(
            {
                **case,
                "expected": [{"id": s.item_id, "score": s.score, "used": s.used} for s in scored],
            }
        )
    return {
        "method": METHOD,
        "default_threshold": DEFAULT_THRESHOLD,
        "notes": [
            "Words: lowercase, NFKD, drop combining marks, then runs of [a-z0-9]. Everything else "
            "(punctuation, other scripts) separates words and is lost.",
            "A three-gram is three consecutive words; a text of three words or fewer is one "
            "three-gram (the whole text), a text without words has none.",
            "Score = |answer three-grams in the item| / |answer three-grams| (a set, so repeats "
            "count once); 0 when the answer has none.",
            "The score is rounded to 4 decimals with round half to even on the exact double "
            "(Python `round(x, 4)`), then `used = score >= threshold`.",
            "`threshold` defaults to `default_threshold` when a case has none.",
        ],
        "cases": cases,
    }


# --- usage-turns.json -------------------------------------------------------------------------


def _span(
    span_id: str,
    name: str,
    end_ns: int,
    attributes: Json | None = None,
    parent: str = "",
) -> Json:
    return {
        "span_id": span_id,
        "parent_id": parent,
        "name": name,
        "end_ns": end_ns,
        "attributes": attributes or {},
    }


def _docs(prefix: str, docs: list[tuple[str, str | None]]) -> Json:
    attrs: Json = {}
    for i, (doc_id, text) in enumerate(docs):
        attrs[f"{prefix}.{i}.document.id"] = doc_id
        if text is not None:
            attrs[f"{prefix}.{i}.document.content"] = text
    return attrs


def _retriever(span_id: str, parent: str, end_ns: int, docs: list[tuple[str, str | None]]) -> Json:
    attrs = {"openinference.span.kind": "RETRIEVER", **_docs("retrieval.documents", docs)}
    return _span(span_id, "retrieval", end_ns, attrs, parent)


def _llm(span_id: str, parent: str, end_ns: int, answer: str) -> Json:
    attrs = {
        "openinference.span.kind": "LLM",
        "llm.output_messages.0.message.content": answer,
        "output.value": answer,
    }
    return _span(span_id, "llm.answer", end_ns, attrs, parent)


def _turn_root(end_ns: int, output: str | None, extra: Json | None = None) -> Json:
    attrs: Json = {"openinference.span.kind": "AGENT", **(extra or {})}
    if output is not None:
        attrs["output.value"] = output
    return _span("0000000000000001", "agent.turn", end_ns, attrs)


_PART = "llm.output_messages.0.message.contents.{}.message_content.text"
_REFUND = "Refunds are accepted within 30 days of purchase with the original receipt."
_SHIPPING = "Standard shipping takes three to five business days within the country."
_ANSWER = "Refunds are accepted within 30 days of purchase. Standard shipping takes five days."


def _tool(span_id: str, result: object, end_ns: int, attributes: Json | None = None) -> Json:
    attrs: Json = {
        "openinference.span.kind": "TOOL",
        "input.value": "query",
        "output.value": result if isinstance(result, str) else json.dumps(result),
        **(attributes or {}),
    }
    return _span(span_id, "execute_tool search", end_ns, attrs, "0000000000000001")


def _tool_turn(name: str, tool: Json, extra: Json | None = None) -> Json:
    """A turn whose only retrieval is a tool result (remote retrieval): SDK-only cases."""
    return {
        "name": name,
        "tool_results": True,
        "spans": [
            _turn_root(900, _ANSWER),
            tool,
            _llm("0000000000000003", "0000000000000001", 800, _ANSWER),
        ],
        **(extra or {}),
    }


_FOUND = [{"id": "refund", "text": _REFUND, "score": 0.9}, {"id": "ship", "text": _SHIPPING}]


def _tool_cases() -> list[Json]:
    marker: Json = {"ctxflow.retrieval.tool": True}
    return [
        _tool_turn(
            "tool result of a marked retrieval tool: items scored, no retrieval span",
            _tool("0000000000000002", _FOUND, 400, marker),
        ),
        _tool_turn(
            "tool result as an MCP CallToolResult whose text is JSON",
            _tool(
                "0000000000000002",
                {"content": [{"type": "text", "text": json.dumps({"documents": _FOUND})}]},
                400,
                marker,
            ),
        ),
        _tool_turn(
            "tool named in the configured retrieval tools",
            _tool("0000000000000002", {"results": _FOUND}, 400, {"tool.name": "search"}),
            {"retrieval_tools": ["search"]},
        ),
        _tool_turn(
            "a tool that is not a retrieval tool is never read (list of ids)",
            _tool(
                "0000000000000002",
                [{"id": "42", "text": "Order 42 shipped on Monday."}],
                400,
                {"tool.name": "list_orders"},
            ),
        ),
        _tool_turn(
            "a tool that is not a retrieval tool is never read (results with content)",
            _tool(
                "0000000000000002",
                {"results": [{"id": "T-9", "content": _REFUND}]},
                400,
                {"tool.name": "get_ticket"},
            ),
        ),
        _tool_turn(
            "entries with an id and no text are not items (turn stays complete)",
            _tool(
                "0000000000000002",
                [{"id": "refund", "text": _REFUND}, {"id": "orphan"}],
                400,
                marker,
            ),
        ),
        _tool_turn(
            "marked tool whose result is plain text: no items",
            _tool("0000000000000002", "Refunds take 30 days.", 400, marker),
        ),
    ]


TURN_CASES: list[Json] = [
    {
        "name": "OpenInference RAG turn: plain answer on the root",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever(
                "0000000000000002",
                "0000000000000001",
                400,
                [("refund", _REFUND), ("ship", _SHIPPING), ("misc", "Gift cards never expire.")],
            ),
            _llm("0000000000000003", "0000000000000001", 800, _ANSWER),
        ],
    },
    {
        "name": "answer is the last model output when the root output is JSON state",
        "spans": [
            _turn_root(900, json.dumps({"answer": _ANSWER, "context": [_REFUND, _SHIPPING]})),
            _retriever(
                "0000000000000002",
                "0000000000000001",
                400,
                [("refund", _REFUND), ("ship", _SHIPPING)],
            ),
            _llm("0000000000000003", "0000000000000001", 500, "an earlier draft that is not used"),
            _llm("0000000000000004", "0000000000000001", 800, _ANSWER),
        ],
    },
    {
        "name": "root plain-text output wins over the model output",
        "spans": [
            _turn_root(900, "Refunds are accepted within 30 days of purchase."),
            _retriever(
                "0000000000000002",
                "0000000000000001",
                400,
                [("refund", _REFUND), ("ship", _SHIPPING)],
            ),
            _llm("0000000000000003", "0000000000000001", 800, _ANSWER),
        ],
    },
    {
        "name": "no answer text: nothing to evaluate",
        "spans": [
            _turn_root(900, None),
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
        ],
        "expect_none": True,
    },
    {
        "name": "item without text: scored items only, turn incomplete",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever(
                "0000000000000002", "0000000000000001", 400, [("refund", _REFUND), ("gone", None)]
            ),
        ],
    },
    {
        "name": "retrieval span without items counts as found",
        "spans": [
            _turn_root(900, _ANSWER),
            _span(
                "0000000000000002",
                "retrieval",
                300,
                {"openinference.span.kind": "RETRIEVER"},
                "0000000000000001",
            ),
            _retriever("0000000000000003", "0000000000000001", 400, [("refund", _REFUND)]),
        ],
    },
    {
        "name": "turn without retrieval: no items, complete",
        "spans": [_turn_root(900, _ANSWER)],
    },
    {
        "name": "reranker repeats an id: texts merge, the id is scored once",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever(
                "0000000000000002", "0000000000000001", 400, [("refund", None), ("ship", _SHIPPING)]
            ),
            _span(
                "0000000000000003",
                "rerank",
                450,
                {
                    "openinference.span.kind": "RERANKER",
                    **_docs(
                        "reranker.output_documents", [("refund", _REFUND), ("ship", _SHIPPING)]
                    ),
                },
                "0000000000000001",
            ),
        ],
    },
    {
        "name": "retrieval documents can be scored from several retrieval spans",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
            _retriever(
                "0000000000000003",
                "0000000000000001",
                450,
                [("ship", _SHIPPING), ("refund", _REFUND)],
            ),
        ],
    },
    {
        "name": "OTel GenAI: retrieval documents and output messages as JSON",
        "spans": [
            _turn_root(900, None),
            _span(
                "0000000000000002",
                "retrieval kb",
                400,
                {
                    "gen_ai.operation.name": "retrieval",
                    "gen_ai.retrieval.documents": json.dumps(
                        [
                            {"id": "refund", "content": _REFUND, "score": 0.9},
                            {"id": "ship", "text": _SHIPPING},
                        ]
                    ),
                },
                "0000000000000001",
            ),
            _span(
                "0000000000000003",
                "chat model",
                800,
                {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.output.messages": json.dumps(
                        [{"role": "assistant", "parts": [{"type": "text", "content": _ANSWER}]}]
                    ),
                },
                "0000000000000001",
            ),
        ],
    },
    {
        "name": "OpenLLMetry completion",
        "spans": [
            _turn_root(900, None),
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
            _span(
                "0000000000000003",
                "openai.chat",
                800,
                {"llm.request.type": "chat", "gen_ai.completion.0.content": _ANSWER},
                "0000000000000001",
            ),
        ],
    },
    {
        "name": "OpenInference message contents (text parts) are joined in order",
        "spans": [
            _turn_root(900, None),
            _retriever(
                "0000000000000002",
                "0000000000000001",
                400,
                [("refund", _REFUND), ("ship", _SHIPPING)],
            ),
            _span(
                "0000000000000003",
                "llm",
                800,
                {
                    "openinference.span.kind": "LLM",
                    _PART.format(1): "Standard shipping takes five days.",
                    _PART.format(0): "Refunds are accepted within 30 days of purchase.",
                },
                "0000000000000001",
            ),
        ],
    },
    {
        "name": "identity from the spans: session, user and turn",
        "spans": [
            _turn_root(900, _ANSWER, {"session.id": "s-1", "user.id": "u-7", "ctxflow.turn": 4}),
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
        ],
    },
    {
        "name": "identity: conversation id stands in for the session, long values are dropped",
        "spans": [
            _turn_root(900, _ANSWER, {"gen_ai.conversation.id": "conv-9", "user.id": "u" * 300}),
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
        ],
    },
    {
        "name": "root with a remote parent",
        "spans": [
            {
                **_span(
                    "0000000000000001",
                    "agent.turn",
                    900,
                    {"output.value": _ANSWER},
                    "00000000000000ff",
                ),
                "remote_parent": True,
            },
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
        ],
    },
    {
        "name": "no root seen: anchored on the last span, turn incomplete",
        "spans": [
            _retriever("0000000000000002", "00000000000000aa", 400, [("refund", _REFUND)]),
            _llm("0000000000000003", "00000000000000aa", 800, _ANSWER),
        ],
    },
    {
        "name": "buffer limit hit: truncated turn is incomplete",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever("0000000000000002", "0000000000000001", 400, [("refund", _REFUND)]),
        ],
        "truncated": True,
    },
    {
        "name": "blank text counts as missing",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever(
                "0000000000000002",
                "0000000000000001",
                400,
                [("refund", _REFUND), ("blank", "   \n ")],
            ),
        ],
    },
    *_tool_cases(),
    {
        "name": "ids are taken as stored: an integer is its digits, spaces are kept",
        "spans": [
            _turn_root(900, _ANSWER),
            _span(
                "0000000000000002",
                "retrieval",
                400,
                {
                    "openinference.span.kind": "RETRIEVER",
                    "retrieval.documents.0.document.id": 42,
                    "retrieval.documents.0.document.content": _REFUND,
                    "retrieval.documents.1.document.id": " padded ",
                    "retrieval.documents.1.document.content": _SHIPPING,
                    "retrieval.documents.2.document.id": True,
                    "retrieval.documents.2.document.content": "Gift cards never expire.",
                },
                "0000000000000001",
            ),
        ],
    },
    {
        "name": "custom threshold",
        "spans": [
            _turn_root(900, _ANSWER),
            _retriever(
                "0000000000000002",
                "0000000000000001",
                400,
                [("refund", _REFUND), ("ship", _SHIPPING)],
            ),
        ],
        "threshold": 0.6,
    },
]


def _raw_spans(case: Json) -> list[RawSpan]:
    return [
        RawSpan(
            trace_id=TRACE,
            span_id=s["span_id"],
            parent_id=s["parent_id"],
            end_ns=s["end_ns"],
            name=s["name"],
            remote_parent=bool(s.get("remote_parent", False)),
            attributes=s["attributes"],
        )
        for s in case["spans"]
    ]


def _expected_turn(case: Json) -> Json | None:
    tools = frozenset(case.get("retrieval_tools", ()))
    records = [extract(raw, True, tools) for raw in _raw_spans(case)]
    threshold = float(case.get("threshold", DEFAULT_THRESHOLD))
    usage = evaluate_records(
        TRACE, records, find_root(records), threshold, bool(case.get("truncated", False))
    )
    if usage is None:
        return None
    ident = usage.identity
    return {
        "parent_span_id": usage.parent_span_id,
        "chunk_ids": [i.item_id for i in usage.items],
        "scores": [i.score for i in usage.items],
        "used_chunk_ids": [i.item_id for i in usage.items if i.used],
        "threshold": usage.threshold,
        "complete": usage.complete,
        "expected_retrievals": usage.expected_retrievals,
        "found_retrievals": usage.found_retrievals,
        "session_id": ident.session_id,
        "user_id": ident.user_id,
        "turn": ident.turn,
    }


def turn_vectors() -> Json:
    """Expected usage of every turn case (`expected` is `null` when the turn has no answer)."""
    cases = []
    for case in TURN_CASES:
        out = {k: v for k, v in case.items() if k != "expect_none"}
        expected = _expected_turn(case)
        if (expected is None) != bool(case.get("expect_none", False)):
            raise SystemExit(f"case {case['name']!r}: expect_none does not match the result")
        cases.append({**out, "expected": expected})
    return {
        "method": METHOD,
        "default_threshold": DEFAULT_THRESHOLD,
        "notes": [
            "`spans` are the spans of one trace, finished, with their attributes as they are in "
            "the process (content present). Ids are lowercase hex.",
            "Root: among spans without parent or with `remote_parent`, the one that ended last; "
            "if there is none, the last `agent.turn` span; else no root. `parent_span_id` is the "
            "root, or the span that ended last when there is no root.",
            "Answer: plain-text `output.value` of the root; else the output text of the model "
            "span that ended last (OpenInference `llm.output_messages.*`, OpenLLMetry "
            "`gen_ai.completion.*`, OTel GenAI `gen_ai.output.messages`); else the root "
            "`output.value` (JSON); else the `output.value` of the span that ended last "
            "(not of retriever, reranker, tool or embedding spans). No answer: `expected` null.",
            "Items: `retrieval.documents.N.document.{id,content,score}`, "
            "`reranker.output_documents.*` and `gen_ai.retrieval.documents` (JSON list with "
            "`id` and `content` or `text`). An item needs an id; one id is scored once, its text "
            "filled from any span that has it; only items with text are scored.",
            "Cases with `tool_results: true` are for the SDK only: it reads the result of a "
            "retrieval tool call (a tool span with `ctxflow.retrieval.tool` true, or named in "
            "`retrieval_tools`) as items, and only entries with an id AND a text; the result of "
            "any other tool is never read. The collector (T9) sees the retrieval span of the "
            "server in the same trace, so it need not implement these cases and may skip them.",
            "The vectors give the evaluation of every turn. The SDK emits a usage span only for a "
            "turn that retrieved something (`expected_retrievals` > 0 or items): a turn without "
            "retrieval gets no span there (a collector may still emit it).",
            "Retrieval span: has documents, or kind RETRIEVER/RERANKER, or is named `retrieval`, "
            "or has `gen_ai.operation.name` = `retrieval`. `found_retrievals` counts those with "
            "no items or with some text.",
            "`complete`: a root was seen, the turn was not truncated, every retrieval span is "
            "found and every item has text.",
            "Identity: first value found, root first: `session.id` or `gen_ai.conversation.id`, "
            "`user.id`, `ctxflow.turn` (an int). Strings over 256 characters are dropped.",
        ],
        "cases": cases,
    }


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
]


TEXT_KEY = "ctxflow-test-hmac-key"


def _key_id(key: str) -> str:
    """Key id of a test key: the first 8 hex of HMAC-SHA256(key, KEY_ID_INPUT) (ADR-014)."""
    return hmac.new(key.encode(), KEY_ID_INPUT, hashlib.sha256).hexdigest()[:8]


def _keyed(key: str, data: bytes) -> str:
    """`k:<key id>:<hex>` of HMAC-SHA256(key, data): the recognizable keyed form."""
    return f"k:{_key_id(key)}:{hmac.new(key.encode(), data, hashlib.sha256).hexdigest()}"


KEYED_NOTE = (
    "Every keyed value is `k:<key id>:<lowercase hex>` (ADR-014): `key_id` is the first 8 hex of "
    "HMAC-SHA256(key, UTF-8 `key_id_input`), so any process recognizes a value keyed with its key."
)


def text_vectors() -> Json:
    """Normalized text, keyed and unkeyed hash of every text case (`null` for no text)."""
    key = TEXT_KEY.encode()
    return {
        "algorithm": "`k:<key id>:` + HMAC-SHA256 under the key, over the UTF-8 bytes of the "
        "normalized text, as lowercase hex",
        "key": TEXT_KEY,
        "key_id_input": KEY_ID_INPUT.decode(),
        "key_id": _key_id(TEXT_KEY),
        "notes": [
            KEYED_NOTE,
            "Normalization: Unicode NFC, then every run of Unicode White_Space characters "
            "(U+0009-U+000D, U+0020, U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, "
            "U+202F, U+205F, U+3000) becomes one space, then trim. Case and other characters "
            "(zero-width space, ASCII separators U+001C-U+001F) are kept.",
            "The key is the customer's `CTXFLOW_HMAC_KEY` (UTF-8 bytes); `key` here is a test key.",
            "A text with nothing left after normalization has no hash (`null`).",
            "With custody (`CTXFLOW_CUSTODY=on` or `collector`) and without a key there is no "
            "hash at all (`null` for every text): never an unkeyed sha256. `no_key_hash` is the "
            "expected value of every case in that mode.",
            "Without custody (`CTXFLOW_CUSTODY=off`, the default, ADR-014) and without a key the "
            "hash is the plain sha256 of the same normalized bytes: `unkeyed_hash`. With a key it "
            "is `hash` in every mode.",
        ],
        "no_key_hash": None,
        "cases": [
            {
                "text": t,
                "normalized": normalize_text(t),
                "hash": text_hash(t, key),
                "unkeyed_hash": (
                    hashlib.sha256(normalize_text(t).encode()).hexdigest()
                    if normalize_text(t)
                    else None
                ),
            }
            for t in TEXT_CASES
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


def source_vectors() -> Json:
    """Keyed and unkeyed hash of the bytes of every document case."""
    return {
        "algorithm": "`k:<key id>:` + HMAC-SHA256 under the key, over the document bytes as they "
        "are, as lowercase hex",
        "key": TEXT_KEY,
        "key_id_input": KEY_ID_INPUT.decode(),
        "key_id": _key_id(TEXT_KEY),
        "notes": [
            KEYED_NOTE,
            "`ctxflow.source_hash`: the bytes of the original document, with no normalization "
            "(text is not NFC-normalized and whitespace is kept: a changed byte is a new "
            "document). A string input is its UTF-8 bytes. The key is `CTXFLOW_HMAC_KEY` "
            "(UTF-8 bytes); `key` here is a test key.",
            "With custody (`CTXFLOW_CUSTODY=on` or `collector`) and without a key there is no "
            "hash (`null`, the attribute is not emitted), never an unkeyed sha256.",
            "Without custody (`CTXFLOW_CUSTODY=off`, the default, ADR-014) and without a key the "
            "hash is the plain sha256 of the same bytes: `unkeyed_hash`. With a key it is `hash` "
            "in every mode.",
            "`data_hex` is the document as lowercase hex.",
        ],
        "no_key_hash": None,
        "cases": [
            {
                "data_hex": d.hex(),
                "hash": _keyed(TEXT_KEY, d),
                "unkeyed_hash": hashlib.sha256(d).hexdigest(),
            }
            for d in SOURCE_CASES
        ],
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


PSEUDONYM_IDS: list[str] = [
    "refund-policy#0",
    "3f1c2b6e-0f4a-5c1d-9a52-7b9a2d7e4c10",
    "9f86d081884c7d659a2feaa0c55ad015",  # a library id: sha256(filename+text+page+seq)[:32]
    "kb/Caf\u00e9.md:3",
    "  spaces kept  ",
]


def _hmac_hex(key: str, data: bytes) -> str:
    return hmac.new(key.encode(), data, hashlib.sha256).hexdigest()


def recognition_cases() -> list[Json]:
    """Ids that look keyed: only `k:<id of the key>:<64 lowercase hex>` is its own pseudonym; any
    other form (another key id, upper case, missing or extra parts, wrong lengths, `K:`) is an id
    like any other and is pseudonymized. The expected value is computed here, not by the SDK."""
    kid = _key_id(TEXT_KEY)
    hex64 = hashlib.sha256(b"recognition").hexdigest()
    ids = [
        f"k:{kid}:{hex64}",  # keyed with this key: itself (idempotent)
        f"k:deadbeef:{hex64}",  # another key id
        f"k:{kid}:{hex64.upper()}",  # upper-case hex
        f"k::{hex64}",  # no key id
        f"k:{kid}:{hex64}:x",  # extra part
        f"k:{kid}::{hex64}",  # extra colon
        f"k:{kid}:{hex64[:63]}",  # 63 hex
        f"k:{kid}:{hex64}0",  # 65 hex
        f"k:{kid[:7]}:{hex64}",  # 7-hex key id
        f"K:{kid}:{hex64}",  # upper-case prefix
        f"k:{kid}:{hex64[:12]}",  # label shape, not an id pseudonym
        f" k:{kid}:{hex64}",  # leading space (ids are never trimmed)
    ]
    own = re.compile(f"k:{kid}:[0-9a-f]{{64}}")
    return [
        {"id": i, "pseudonym": i if own.fullmatch(i) else _keyed(TEXT_KEY, i.encode())} for i in ids
    ]


def chunk_id_vectors() -> Json:
    """Chunk id (C2) of the coordinates of a chunk."""
    return {
        "algorithm": "uuid5(NAMESPACE, 'source_id|source_version|chunker_version|ordinal'), "
        "NAMESPACE = uuid5(NAMESPACE_DNS, 'ctxflow')",
        "notes": [
            "The ordinal of a document without a stable id is content-free by itself: `h:<first 16 "
            "hex of the keyed source_hash of the text>` with `CTXFLOW_HMAC_KEY` (same rule as "
            "`source-hash.json`), `o:<occurrence>:<index>` (LlamaIndex) or "
            "`o:<elements>:<page>:<index>` (Unstructured) without a key, and a random "
            "`u:<12 hex>` source id when there is no filename. With custody never a plain digest; "
            "with `CTXFLOW_CUSTODY=off` (ADR-014) and no key the `h:` forms use the unkeyed "
            "`source_hash` (plain sha256) instead.",
            "`pseudonym`: with custody (`CTXFLOW_CUSTODY=on` or `collector`) every exported chunk "
            "id (`ctxflow.chunks.ids`, `ctxflow.retrieval.item_ids`, `ctxflow.usage.*chunk_ids`, "
            "`retrieval.documents.N.document.id`) is the HMAC of the id under "
            "`CTXFLOW_HMAC_KEY`; without a key there is none. With `CTXFLOW_CUSTODY=off` the ids "
            "leave as the store holds them (`as_id`), with or without a key.",
        ],
        "pseudonym": {
            "algorithm": "`k:<key id>:` + HMAC-SHA256 under the key over the UTF-8 bytes of the id "
            "exactly as the store holds it (no normalization), as lowercase hex. An id that "
            "already is `k:<key id>:<64 hex>` of this key is its own pseudonym (never hashed "
            "twice).",
            "key": TEXT_KEY,
            "key_id_input": KEY_ID_INPUT.decode(),
            "key_id": _key_id(TEXT_KEY),
            "no_key_hash": None,
            "cases": [
                {
                    "id": i,
                    "hash": _keyed(TEXT_KEY, i.encode()),
                }
                for i in PSEUDONYM_IDS
            ],
            "recognition": recognition_cases(),
        },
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


FILES: dict[str, Any] = {
    "chunk-id.json": chunk_id_vectors,
    "source-hash.json": source_vectors,
    "usage-score.json": score_vectors,
    "usage-turns.json": turn_vectors,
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
                print(f"stale: {path.relative_to(ROOT)}; run `python tools/usage_vectors_gen.py`")
                stale = True
        else:
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
