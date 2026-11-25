"""Pull the answer text and the retrieved items out of one span's attributes.

Shared by the SDK usage processor and the edge worker (the worker re-exports it until T11).

Reads the content keys of the dialect maps: OpenInference (`output.value`,
`llm.output_messages.*`, `retrieval.documents.*`, `reranker.output_documents.*`), OTel GenAI
(`gen_ai.output.messages`, `gen_ai.retrieval.documents`) and OpenLLMetry's `gen_ai.completion.*`.
Only the compact result is buffered; the rest of the span is dropped at once.
"""

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from ctxflow_semconv import (
    AGENT_TURN_SPAN,
    CUSTODY_HMAC_PREFIX,
    CUSTODY_LEN_PREFIX,
    CUSTODY_STATUS_DESCRIPTION_LEN,
    GEN_AI_CONVERSATION_ID,
    GEN_AI_OPERATION,
    OPERATION_INVOKE_AGENT,
    RETRIEVAL_SPAN,
    RETRIEVAL_TOOL,
    SESSION_ID,
    TURN,
    USER_ID,
)
from opentelemetry.sdk.trace import ReadableSpan

from ctxflow_otel.text import as_id

__all__ = [
    "MAX_IDENTITY_LEN",
    "Doc",
    "Identity",
    "RawSpan",
    "SpanRecord",
    "extract",
    "from_readable",
]

_DOC_KEY: Final = re.compile(
    r"(?:retrieval\.documents|reranker\.output_documents)\.(\d+)\.document\.(id|content|score)"
)
_OI_CONTENT: Final = re.compile(
    r"llm\.output_messages\.(\d+)\.message\.(?:content|contents\.(\d+)\.message_content\.text)"
)
_OLL_CONTENT: Final = re.compile(r"gen_ai\.completion\.(\d+)\.content")
_RETRIEVAL_KINDS: Final = frozenset({"RETRIEVER", "RERANKER"})
_NON_ANSWER_KINDS: Final = frozenset({"RETRIEVER", "RERANKER", "TOOL", "EMBEDDING"})
_KIND_KEY: Final = "openinference.span.kind"
_TURN_KINDS: Final = frozenset({"LLM", "CHAIN", "AGENT"})
# OTel GenAI `gen_ai.operation.name` of a retrieval, and of the spans that make a stripped turn.
_GENAI_RETRIEVAL_OP: Final = "retrieval"
_GENAI_TURN_OPS: Final = frozenset(
    {"chat", "text_completion", "generate_content", OPERATION_INVOKE_AGENT}
)
# OpenLLMetry `llm.request.type` of a model call.
_OLL_TYPE_KEY: Final = "llm.request.type"
_OLL_TURN_TYPES: Final = frozenset({"chat", "completion"})
MAX_IDENTITY_LEN: Final = 256
_RECORD_OVERHEAD: Final = 400
_DOC_OVERHEAD: Final = 200


@dataclass(frozen=True, slots=True)
class RawSpan:
    """A decoded OTLP span: ids as lowercase hex, `parent_id` empty for a trace root."""

    trace_id: str
    span_id: str
    parent_id: str
    end_ns: int
    name: str
    remote_parent: bool
    attributes: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Doc:
    """A retrieved item: id, text (None if the span carried none) and retriever score."""

    item_id: str
    text: str | None
    score: float | None


@dataclass(frozen=True, slots=True)
class Identity:
    """Turn identity found on a span; each field is optional."""

    session_id: str | None = None
    user_id: str | None = None
    turn: int | None = None


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """What the worker keeps of a span.

    `llm_answer` is text of a model output (message content, GenAI messages, completions);
    `output_value` is a plain `output.value`. Every span is recorded (for the trace shape);
    the text fields are empty on spans that carry none.
    """

    span_id: str
    parent_id: str
    end_ns: int
    remote_parent: bool = False
    is_agent: bool = False
    is_retrieval: bool = False
    llm_answer: str | None = None
    output_value: str | None = None
    docs: tuple[Doc, ...] = ()
    identity: Identity = field(default_factory=Identity)
    identity_dropped: int = 0
    content_stripped: bool = False
    stripped_turn_kind: bool = False
    is_tool: bool = False

    @property
    def nbytes(self) -> int:
        """Estimated memory held by this record (strings via `sys.getsizeof`, plus overhead)."""
        total = _RECORD_OVERHEAD + sys.getsizeof(self.span_id) + sys.getsizeof(self.parent_id)
        for text in (self.llm_answer, self.output_value):
            total += sys.getsizeof(text) if text else 0
        total += sum(
            sys.getsizeof(v) for v in (self.identity.session_id, self.identity.user_id) if v
        )
        for doc in self.docs:
            total += _DOC_OVERHEAD + sys.getsizeof(doc.item_id)
            total += sys.getsizeof(doc.text) if doc.text else 0
        return total


def _as_text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _genai_text(raw: object) -> str | None:
    """Text parts of `gen_ai.output.messages`: a JSON string or an already structured value."""
    parsed: object = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return _as_text(raw)
    texts: list[str] = []
    for message in parsed if isinstance(parsed, list) else [parsed]:
        if not isinstance(message, dict):
            continue
        parts = message.get("parts")
        if isinstance(parts, list):
            texts.extend(
                t for p in parts if isinstance(p, dict) if (t := _as_text(p.get("content")))
            )
        elif t := _as_text(message.get("content")):
            texts.append(t)
    return "\n".join(texts) or None


def _ordered(found: dict[tuple[int, int], str]) -> str | None:
    return "\n".join(found[k] for k in sorted(found)) or None


def _llm_answer(attrs: Mapping[str, object]) -> str | None:
    """Model output text: message content, GenAI messages or legacy completions."""
    found: dict[tuple[int, int], str] = {}
    legacy: dict[tuple[int, int], str] = {}
    for key, value in attrs.items():
        text = _as_text(value)
        if text is None:
            continue
        if m := _OI_CONTENT.fullmatch(key):
            found[int(m[1]), int(m[2] or 0)] = text
        elif m := _OLL_CONTENT.fullmatch(key):
            legacy[int(m[1]), 0] = text
    return _ordered(found) or _ordered(legacy) or _genai_text(attrs.get("gen_ai.output.messages"))


def _output_value(attrs: Mapping[str, object]) -> str | None:
    if attrs.get(_KIND_KEY) in _NON_ANSWER_KINDS:
        return None
    return _as_text(attrs.get("output.value"))


def _score(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _indexed_docs(attrs: Mapping[str, object]) -> list[Doc]:
    fields: dict[tuple[str, int], dict[str, object]] = {}
    for key, value in attrs.items():
        if m := _DOC_KEY.fullmatch(key):
            prefix = key.split(".document.")[0].rsplit(".", 1)[0]
            fields.setdefault((prefix, int(m[1])), {})[m[2]] = value
    docs = []
    for _, f in sorted(fields.items()):
        if item_id := as_id(f.get("id")):
            docs.append(Doc(item_id, _as_text(f.get("content")), _score(f.get("score"))))
    return docs


def _genai_docs(raw: object) -> list[Doc]:
    """Documents of `gen_ai.retrieval.documents` (JSON string or native list of objects)."""
    parsed: object = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
    docs = []
    for entry in parsed if isinstance(parsed, list) else []:
        if isinstance(entry, dict) and (item_id := as_id(entry.get("id"))):
            text = _as_text(entry.get("content")) or _as_text(entry.get("text"))
            docs.append(Doc(item_id, text, _score(entry.get("score"))))
    return docs


_TOOL_RESULT_KEYS: Final = ("output.value", "gen_ai.tool.call.result")
_TOOL_OPS: Final = frozenset({"execute_tool"})
_TOOL_LISTS: Final = (
    "documents",
    "results",
    "items",
    "chunks",
    "hits",
    "matches",
    "structuredContent",
)
_TOOL_ID_KEYS: Final = ("id", "chunk_id", "document_id")
_TOOL_TEXT_KEYS: Final = ("text", "content", "page_content", "chunk")
_TOOL_DEPTH: Final = 3
_TOOL_NAMES: Final = ("mcp.tool", "tool.", "agent.tool_call", "execute_tool")


def _entry_docs(entries: list[object]) -> list[Doc]:
    """The objects of a list that have an id and a text, as documents (an id alone is not one)."""
    docs = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        item_id = next((i for k in _TOOL_ID_KEYS if (i := as_id(entry.get(k)))), None)
        text = next((t for k in _TOOL_TEXT_KEYS if (t := _as_text(entry.get(k)))), None)
        if item_id is not None and text is not None:
            docs.append(Doc(item_id, text, _score(entry.get("score"))))
    return docs


def _tool_entries(parsed: object, depth: int) -> list[Doc]:
    """Documents in a decoded tool result: a list of objects, an object that holds such a list, or
    an MCP `CallToolResult` whose text parts are themselves JSON."""
    if depth > _TOOL_DEPTH:
        return []
    if isinstance(parsed, list):
        return _entry_docs(parsed)
    if not isinstance(parsed, dict):
        return []
    nested = [parsed.get(key) for key in _TOOL_LISTS]
    parts = parsed.get("content")
    if isinstance(parts, list):
        nested += [
            _loads(t) for p in parts if isinstance(p, dict) and (t := _as_text(p.get("text")))
        ]
    return next((found for n in nested if (found := _tool_entries(n, depth + 1))), [])


def _loads(raw: str) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _tool_docs(attrs: Mapping[str, object]) -> list[Doc]:
    """Retrieved items in the result of a tool call (remote retrieval, for example over MCP).

    Only results that carry an id per item count: an item without id cannot be joined to anything.
    """
    for key in _TOOL_RESULT_KEYS:
        raw = attrs.get(key)
        parsed = _loads(raw) if isinstance(raw, str) else raw
        if docs := _tool_entries(parsed, 0):
            return docs
    return []


def _identity(attrs: Mapping[str, object]) -> tuple[Identity, int]:
    """Identity of a span and how many values were dropped for exceeding `MAX_IDENTITY_LEN`."""
    turn = attrs.get(TURN)
    session = _as_text(attrs.get(SESSION_ID)) or _as_text(attrs.get(GEN_AI_CONVERSATION_ID))
    user = _as_text(attrs.get(USER_ID))
    dropped = sum(1 for v in (session, user) if v is not None and len(v) > MAX_IDENTITY_LEN)
    return (
        Identity(
            None if session is not None and len(session) > MAX_IDENTITY_LEN else session,
            None if user is not None and len(user) > MAX_IDENTITY_LEN else user,
            turn if isinstance(turn, int) and not isinstance(turn, bool) else None,
        ),
        dropped,
    )


def _custody_marked(attrs: Mapping[str, object]) -> bool:
    """True if the span carries custody markers of removed content (not only the status text)."""
    return any(
        k.startswith((CUSTODY_LEN_PREFIX, CUSTODY_HMAC_PREFIX))
        and k != CUSTODY_STATUS_DESCRIPTION_LEN
        for k in attrs
    )


def from_readable(span: ReadableSpan) -> RawSpan | None:
    """The `RawSpan` view of a finished SDK span, or `None` if it has no valid context."""
    context = span.get_span_context()
    if context is None or span.end_time is None:
        return None
    return RawSpan(
        trace_id=f"{context.trace_id:032x}",
        span_id=f"{context.span_id:016x}",
        parent_id=f"{span.parent.span_id:016x}" if span.parent is not None else "",
        end_ns=span.end_time,
        name=span.name,
        remote_parent=span.parent is not None and span.parent.is_remote,
        attributes=span.attributes or {},
    )


def _is_retrieval_tool(attrs: Mapping[str, object], names: frozenset[str]) -> bool:
    """A tool call known to return retrieved items: marked `ctxflow.retrieval.tool`, or named."""
    name = attrs.get("tool.name") or attrs.get("gen_ai.tool.name")
    return attrs.get(RETRIEVAL_TOOL) is True or (isinstance(name, str) and name in names)


def extract(
    span: RawSpan, tool_results: bool = False, retrieval_tools: frozenset[str] = frozenset()
) -> SpanRecord:
    """Compact record of `span`. A span whose content cannot be parsed yields no text.

    With `tool_results`, the items (id and text) in the result of a retrieval tool call count as
    retrieved items, not as a retrieval span: the SDK uses it for remote retrieval. A tool call is
    a retrieval tool when it has `ctxflow.retrieval.tool` or its name is in `retrieval_tools`; any
    other tool result is never read (an order list is not retrieved context).
    """
    attrs = span.attributes
    kind = attrs.get(_KIND_KEY)
    operation = attrs.get(GEN_AI_OPERATION)
    try:
        docs = _indexed_docs(attrs) + _genai_docs(attrs.get("gen_ai.retrieval.documents"))
        own_docs = bool(docs)
        is_tool = kind == "TOOL" or operation in _TOOL_OPS or span.name.startswith(_TOOL_NAMES)
        if tool_results and not docs and is_tool and _is_retrieval_tool(attrs, retrieval_tools):
            docs = _tool_docs(attrs)
        answer = _llm_answer(attrs)
    except RecursionError:
        docs, answer = [], None
    identity, identity_dropped = _identity(attrs)
    output_value = _output_value(attrs)
    stripped = (
        _custody_marked(attrs)
        and answer is None
        and output_value is None
        and not any(d.text for d in docs)
    )
    return SpanRecord(
        span_id=span.span_id,
        parent_id=span.parent_id,
        end_ns=span.end_ns,
        remote_parent=span.remote_parent,
        is_agent=span.name == AGENT_TURN_SPAN,
        # The items in a tool result do not make the tool span a retrieval: the retrieval span
        # behind it (when this process has it) already counts.
        is_retrieval=(
            own_docs
            or kind in _RETRIEVAL_KINDS
            or span.name == RETRIEVAL_SPAN
            or operation == _GENAI_RETRIEVAL_OP
        ),
        llm_answer=answer,
        output_value=output_value,
        docs=tuple(docs),
        identity=identity,
        identity_dropped=identity_dropped,
        is_tool=is_tool,
        content_stripped=stripped,
        stripped_turn_kind=stripped
        and (
            kind in _TURN_KINDS
            or operation in _GENAI_TURN_OPS
            or attrs.get(_OLL_TYPE_KEY) in _OLL_TURN_TYPES
        ),
    )
