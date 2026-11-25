package usageprocessor

import (
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"

	"go.opentelemetry.io/collector/pdata/pcommon"
)

// Attribute and span names (the registry in ctxflow-semconv is the source; keep in sync).
const (
	agentTurnSpan      = "agent.turn"
	retrievalSpan      = "retrieval"
	usageSpanName      = "ctxflow.usage"
	sessionID          = "session.id"
	conversationID     = "gen_ai.conversation.id"
	userID             = "user.id"
	turnKey            = "ctxflow.turn"
	genAIOperation     = "gen_ai.operation.name"
	operationInvoke    = "invoke_agent"
	custodyLenPrefix   = "ctxflow.custody.len."
	custodyHMACPrefix  = "ctxflow.custody.hmac."
	custodyStatusLen   = "ctxflow.custody.len.status.description"
	kindKey            = "openinference.span.kind"
	genAIRetrievalOp   = "retrieval"
	olTypeKey          = "llm.request.type"
	maxIdentityLen     = 256
	recordOverhead     = 400
	docOverhead        = 200
	sdkScopePrefix     = "ctxflow_otel"
	sdkAttrPrefix      = "ctxflow.retrieval.item_"
	parentIsRemoteMask = 0x200 // OTLP SpanFlags.SPAN_FLAGS_PARENT_IS_REMOTE_MASK
)

var (
	docKey     = regexp.MustCompile(`^(?:retrieval\.documents|reranker\.output_documents)\.(\d+)\.document\.(id|content|score)$`)
	oiContent  = regexp.MustCompile(`^llm\.output_messages\.(\d+)\.message\.(?:content|contents\.(\d+)\.message_content\.text)$`)
	ollContent = regexp.MustCompile(`^gen_ai\.completion\.(\d+)\.content$`)

	retrievalKinds = set("RETRIEVER", "RERANKER")
	nonAnswerKinds = set("RETRIEVER", "RERANKER", "TOOL", "EMBEDDING")
	turnKinds      = set("LLM", "CHAIN", "AGENT")
	genAITurnOps   = set("chat", "text_completion", "generate_content", operationInvoke)
	ollTurnTypes   = set("chat", "completion")
)

func set(items ...string) map[string]struct{} {
	m := make(map[string]struct{}, len(items))
	for _, i := range items {
		m[i] = struct{}{}
	}
	return m
}

func in(m map[string]struct{}, v any) bool {
	s, ok := v.(string)
	if !ok {
		return false
	}
	_, found := m[s]
	return found
}

// Attrs are the attributes of a span in arrival order (the order decides ties, like the SDK).
type Attrs struct {
	keys []string
	vals map[string]any
}

// NewAttrs builds Attrs from key/value pairs given in order.
func NewAttrs(keys []string, vals map[string]any) Attrs { return Attrs{keys: keys, vals: vals} }

func attrsFromMap(m pcommon.Map) Attrs {
	a := Attrs{vals: make(map[string]any, m.Len())}
	m.Range(func(k string, v pcommon.Value) bool {
		a.keys = append(a.keys, k)
		a.vals[k] = v.AsRaw()
		return true
	})
	return a
}

// RawSpan is a decoded span: ids as lowercase hex, ParentID empty for a trace root.
type RawSpan struct {
	TraceID      string
	SpanID       string
	ParentID     string
	EndNS        uint64
	Name         string
	RemoteParent bool
	Scope        string // instrumentation scope name
	Attrs        Attrs
}

// Doc is a retrieved item: id and text ("" when the span carried none).
type Doc struct {
	ID   string
	Text string
}

// Identity is the turn identity found on a span; empty values are absent.
type Identity struct {
	SessionID string
	UserID    string
	Turn      int64
	HasTurn   bool
}

// SpanRecord is what the processor keeps of a span (no attributes, no resource payload).
// Empty LLMAnswer / OutputValue mean the span carried none.
type SpanRecord struct {
	SpanID, ParentID string
	EndNS            uint64
	RemoteParent     bool
	IsAgent          bool
	IsRetrieval      bool
	LLMAnswer        string
	OutputValue      string
	Docs             []Doc
	Identity         Identity
	IdentityDropped  int
	ContentStripped  bool
	StrippedTurnKind bool
	// SDK: the span comes from the ctxflow SDK (its scope or its read-side attributes), which does
	// its own usage and reports its own state; never a "no text" case.
	SDK bool
}

// NBytes estimates the memory held by the record.
func (r *SpanRecord) NBytes() int {
	n := recordOverhead + len(r.SpanID) + len(r.ParentID) + len(r.LLMAnswer) + len(r.OutputValue) +
		len(r.Identity.SessionID) + len(r.Identity.UserID)
	for _, d := range r.Docs {
		n += docOverhead + len(d.ID) + len(d.Text)
	}
	return n
}

func asInt(s string) (int, bool) {
	i, err := strconv.Atoi(s)
	return i, err == nil
}

type ordered struct{ a, b int }

func orderedText(found map[ordered]string) string {
	keys := make([]ordered, 0, len(found))
	for k := range found {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool {
		if keys[i].a != keys[j].a {
			return keys[i].a < keys[j].a
		}
		return keys[i].b < keys[j].b
	})
	parts := make([]string, len(keys))
	for i, k := range keys {
		parts[i] = found[k]
	}
	return strings.Join(parts, "\n")
}

// genaiText is the text parts of `gen_ai.output.messages` (a JSON string or a structured value).
func genaiText(raw any) string {
	parsed := raw
	if s, ok := raw.(string); ok {
		if err := json.Unmarshal([]byte(s), &parsed); err != nil {
			return asText(s)
		}
	}
	messages, isList := parsed.([]any)
	if !isList {
		messages = []any{parsed}
	}
	var texts []string
	for _, m := range messages {
		msg, ok := m.(map[string]any)
		if !ok {
			continue
		}
		if parts, ok := msg["parts"].([]any); ok {
			for _, p := range parts {
				if part, ok := p.(map[string]any); ok {
					if t := asText(part["content"]); t != "" {
						texts = append(texts, t)
					}
				}
			}
		} else if t := asText(msg["content"]); t != "" {
			texts = append(texts, t)
		}
	}
	return strings.Join(texts, "\n")
}

// llmAnswer is the model output text: message content, legacy completions or GenAI messages.
func llmAnswer(a Attrs) string {
	found := map[ordered]string{}
	legacy := map[ordered]string{}
	for _, key := range a.keys {
		text := asText(a.vals[key])
		if text == "" {
			continue
		}
		if m := oiContent.FindStringSubmatch(key); m != nil {
			i, ok := asInt(m[1])
			j := 0
			if m[2] != "" {
				j, _ = asInt(m[2])
			}
			if ok {
				found[ordered{i, j}] = text
			}
		} else if m := ollContent.FindStringSubmatch(key); m != nil {
			if i, ok := asInt(m[1]); ok {
				legacy[ordered{i, 0}] = text
			}
		}
	}
	if t := orderedText(found); t != "" {
		return t
	}
	if t := orderedText(legacy); t != "" {
		return t
	}
	return genaiText(a.vals["gen_ai.output.messages"])
}

func outputValue(a Attrs) string {
	if in(nonAnswerKinds, a.vals[kindKey]) {
		return ""
	}
	return asText(a.vals["output.value"])
}

func indexedDocs(a Attrs) []Doc {
	type slot struct {
		prefix string
		index  int
	}
	fields := map[slot]map[string]any{}
	for _, key := range a.keys {
		m := docKey.FindStringSubmatch(key)
		if m == nil {
			continue
		}
		prefix := key[:strings.Index(key, ".document.")]
		prefix = prefix[:strings.LastIndex(prefix, ".")]
		i, ok := asInt(m[1])
		if !ok {
			continue
		}
		s := slot{prefix, i}
		if fields[s] == nil {
			fields[s] = map[string]any{}
		}
		fields[s][m[2]] = a.vals[key]
	}
	slots := make([]slot, 0, len(fields))
	for s := range fields {
		slots = append(slots, s)
	}
	sort.Slice(slots, func(i, j int) bool {
		if slots[i].prefix != slots[j].prefix {
			return slots[i].prefix < slots[j].prefix
		}
		return slots[i].index < slots[j].index
	})
	var docs []Doc
	for _, s := range slots {
		if id := AsID(fields[s]["id"]); id != "" {
			docs = append(docs, Doc{ID: id, Text: asText(fields[s]["content"])})
		}
	}
	return docs
}

// decodeJSON decodes with numbers kept as json.Number, so an integer id stays an integer.
func decodeJSON(s string, into *any) error {
	dec := json.NewDecoder(strings.NewReader(s))
	dec.UseNumber()
	if err := dec.Decode(into); err != nil {
		return err
	}
	if _, err := dec.Token(); err != io.EOF {
		return errors.New("trailing data")
	}
	return nil
}

// genaiDocs are the documents of `gen_ai.retrieval.documents` (JSON string or native list).
func genaiDocs(raw any) []Doc {
	parsed := raw
	if s, ok := raw.(string); ok {
		if err := decodeJSON(s, &parsed); err != nil {
			return nil
		}
	}
	entries, _ := parsed.([]any)
	var docs []Doc
	for _, e := range entries {
		entry, ok := e.(map[string]any)
		if !ok {
			continue
		}
		id := AsID(entry["id"])
		if id == "" {
			continue
		}
		text := asText(entry["content"])
		if text == "" {
			text = asText(entry["text"])
		}
		docs = append(docs, Doc{ID: id, Text: text})
	}
	return docs
}

func identityOf(a Attrs) (Identity, int) {
	session := asText(a.vals[sessionID])
	if session == "" {
		session = asText(a.vals[conversationID])
	}
	user := asText(a.vals[userID])
	dropped := 0
	if utf8.RuneCountInString(session) > maxIdentityLen {
		session, dropped = "", dropped+1
	}
	if utf8.RuneCountInString(user) > maxIdentityLen {
		user, dropped = "", dropped+1
	}
	id := Identity{SessionID: session, UserID: user}
	if t, ok := a.vals[turnKey].(int64); ok {
		id.Turn, id.HasTurn = t, true
	}
	return id, dropped
}

// fromSDK: the span carries ctxflow SDK signals (scope `ctxflow_otel*` or `ctxflow.retrieval.item_*`).
func fromSDK(scope string, a Attrs) bool {
	if strings.HasPrefix(scope, sdkScopePrefix) {
		return true
	}
	for _, k := range a.keys {
		if strings.HasPrefix(k, sdkAttrPrefix) {
			return true
		}
	}
	return false
}

// custodyMarked: the span carries markers of removed content (not only the status text).
func custodyMarked(a Attrs) bool {
	for _, k := range a.keys {
		if (strings.HasPrefix(k, custodyLenPrefix) || strings.HasPrefix(k, custodyHMACPrefix)) &&
			k != custodyStatusLen {
			return true
		}
	}
	return false
}

// Extract builds the compact record of a span. A span whose content cannot be parsed yields no text.
func Extract(s RawSpan) SpanRecord {
	a := s.Attrs
	kind := a.vals[kindKey]
	operation := a.vals[genAIOperation]
	docs := append(indexedDocs(a), genaiDocs(a.vals["gen_ai.retrieval.documents"])...)
	answer := llmAnswer(a)
	identity, dropped := identityOf(a)
	output := outputValue(a)
	hasText := false
	for _, d := range docs {
		if d.Text != "" {
			hasText = true
		}
	}
	stripped := custodyMarked(a) && answer == "" && output == "" && !hasText
	return SpanRecord{
		SpanID: s.SpanID, ParentID: s.ParentID, EndNS: s.EndNS, RemoteParent: s.RemoteParent,
		IsAgent: s.Name == agentTurnSpan,
		IsRetrieval: len(docs) > 0 || in(retrievalKinds, kind) || s.Name == retrievalSpan ||
			operation == genAIRetrievalOp,
		SDK: fromSDK(s.Scope, a), LLMAnswer: answer, OutputValue: output, Docs: docs,
		Identity: identity, IdentityDropped: dropped, ContentStripped: stripped,
		StrippedTurnKind: stripped && (in(turnKinds, kind) || in(genAITurnOps, operation) ||
			in(ollTurnTypes, a.vals[olTypeKey])),
	}
}
