package usageprocessor

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"testing"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.uber.org/zap"
)

// The vectors are shared with the SDK (ctxflow-semconv): the same files, the same results.
var conformanceDir = filepath.Join("..", "..", "..", "packages", "semconv", "src", "ctxflow_semconv", "conformance")

const traceHex = "0af7651916cd43dd8448eb211c80319c"

func load(t *testing.T, name string, into any) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(conformanceDir, name))
	if err != nil {
		t.Fatal(err)
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber() // integers stay integers (ctxflow.turn)
	if err := dec.Decode(into); err != nil {
		t.Fatal(err)
	}
}

// native turns json.Number into int64 or float64, recursively.
func native(v any) any {
	switch x := v.(type) {
	case json.Number:
		if i, err := x.Int64(); err == nil {
			return i
		}
		f, _ := x.Float64()
		return f
	case []any:
		for i := range x {
			x[i] = native(x[i])
		}
	case map[string]any:
		for k := range x {
			x[k] = native(x[k])
		}
	}
	return v
}

type scoreCase struct {
	Name      string `json:"name"`
	Answer    string `json:"answer"`
	Threshold *float64
	Items     []struct{ ID, Text string } `json:"items"`
	Expected  []struct {
		ID    string  `json:"id"`
		Score float64 `json:"score"`
		Used  bool    `json:"used"`
	} `json:"expected"`
}

type scoreFile struct {
	DefaultThreshold float64     `json:"default_threshold"`
	Method           string      `json:"method"`
	Cases            []scoreCase `json:"cases"`
}

func TestUsageScoreVectors(t *testing.T) {
	var f scoreFile
	load(t, "usage-score.json", &f)
	if f.Method != Method || f.DefaultThreshold != DefaultThreshold {
		t.Fatalf("method/threshold differ from the vectors: %s %v", f.Method, f.DefaultThreshold)
	}
	for _, c := range f.Cases {
		t.Run(c.Name, func(t *testing.T) {
			threshold := f.DefaultThreshold
			if c.Threshold != nil {
				threshold = *c.Threshold
			}
			var docs []Doc
			for _, it := range c.Items {
				docs = append(docs, Doc{ID: it.ID, Text: it.Text})
			}
			got := scoreItems(c.Answer, docs, threshold)
			if len(got) != len(c.Expected) {
				t.Fatalf("got %d items, want %d", len(got), len(c.Expected))
			}
			for i, want := range c.Expected {
				if got[i].ID != want.ID || got[i].Score != want.Score || got[i].Used != want.Used {
					t.Errorf("item %d: got %+v, want %+v", i, got[i], want)
				}
			}
		})
	}
}

type turnSpan struct {
	SpanID       string         `json:"span_id"`
	ParentID     string         `json:"parent_id"`
	Name         string         `json:"name"`
	EndNS        uint64         `json:"end_ns"`
	RemoteParent bool           `json:"remote_parent"`
	Attributes   map[string]any `json:"attributes"`
}

type turnExpected struct {
	ParentSpanID       string    `json:"parent_span_id"`
	ChunkIDs           []string  `json:"chunk_ids"`
	Scores             []float64 `json:"scores"`
	UsedChunkIDs       []string  `json:"used_chunk_ids"`
	Threshold          float64   `json:"threshold"`
	Complete           bool      `json:"complete"`
	ExpectedRetrievals int       `json:"expected_retrievals"`
	FoundRetrievals    int       `json:"found_retrievals"`
	SessionID          *string   `json:"session_id"`
	UserID             *string   `json:"user_id"`
	Turn               *int64    `json:"turn"`
}

type turnCase struct {
	Name        string        `json:"name"`
	Spans       []turnSpan    `json:"spans"`
	Truncated   bool          `json:"truncated"`
	ToolResults bool          `json:"tool_results"`
	Threshold   *float64      `json:"threshold"`
	Expected    *turnExpected `json:"expected"`
}

type turnFile struct {
	DefaultThreshold float64    `json:"default_threshold"`
	Cases            []turnCase `json:"cases"`
}

// skipForCollector: the `tool_results` cases whose expected items come from reading a tool result
// are SDK-only (the collector sees the retrieval span of the tool server in the same trace and
// reads no tool result). The ones that expect no item, "a tool that is not a retrieval tool is
// never read" and "marked tool whose result is plain text", hold for the collector too and run.
func skipForCollector(c turnCase) bool {
	return c.ToolResults && c.Expected != nil && len(c.Expected.ChunkIDs) > 0
}

func (c turnCase) threshold(def float64) float64 {
	if c.Threshold != nil {
		return *c.Threshold
	}
	return def
}

func rawSpan(s turnSpan) RawSpan {
	keys := make([]string, 0, len(s.Attributes))
	vals := map[string]any{}
	for _, k := range orderedKeys(s.Attributes) {
		keys = append(keys, k)
		vals[k] = native(s.Attributes[k])
	}
	return RawSpan{
		TraceID: traceHex, SpanID: s.SpanID, ParentID: s.ParentID, EndNS: s.EndNS, Name: s.Name,
		RemoteParent: s.RemoteParent, Attrs: NewAttrs(keys, vals),
	}
}

// orderedKeys: JSON objects decode unordered; no case depends on attribute order, so sort.
func orderedKeys(m map[string]any) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	for i := 1; i < len(keys); i++ {
		for j := i; j > 0 && keys[j] < keys[j-1]; j-- {
			keys[j], keys[j-1] = keys[j-1], keys[j]
		}
	}
	return keys
}

func (e *turnExpected) check(t *testing.T, got turnExpected) {
	t.Helper()
	if !reflect.DeepEqual(got, *e) {
		t.Errorf("got %+v\nwant %+v", got, *e)
	}
}

func strp(s string) *string { return &s }

// TestUsageTurnVectorsEvaluate runs extract + evaluate on the vector spans (the whole trace).
func TestUsageTurnVectorsEvaluate(t *testing.T) {
	var f turnFile
	load(t, "usage-turns.json", &f)
	for _, c := range f.Cases {
		if skipForCollector(c) {
			continue
		}
		t.Run(c.Name, func(t *testing.T) {
			var records []*SpanRecord
			for _, s := range c.Spans {
				r := Extract(rawSpan(s))
				records = append(records, &r)
			}
			root := FindRoot(records)
			usage := Evaluate(traceHex, records, root, c.threshold(f.DefaultThreshold), c.Truncated)
			if c.Expected == nil {
				if usage != nil {
					t.Fatalf("expected no usage, got %+v", usage)
				}
				return
			}
			if usage == nil {
				t.Fatal("expected a usage result, got none")
			}
			got := turnExpected{
				ParentSpanID: usage.ParentSpanID, ChunkIDs: []string{}, Scores: []float64{},
				UsedChunkIDs: []string{}, Threshold: usage.Threshold, Complete: usage.Complete,
				ExpectedRetrievals: usage.ExpectedRetrievals, FoundRetrievals: usage.FoundRetrievals,
			}
			for _, it := range usage.Items {
				got.ChunkIDs = append(got.ChunkIDs, it.ID)
				got.Scores = append(got.Scores, it.Score)
				if it.Used {
					got.UsedChunkIDs = append(got.UsedChunkIDs, it.ID)
				}
			}
			if usage.Identity.SessionID != "" {
				got.SessionID = strp(usage.Identity.SessionID)
			}
			if usage.Identity.UserID != "" {
				got.UserID = strp(usage.Identity.UserID)
			}
			if usage.Identity.HasTurn {
				turn := usage.Identity.Turn
				got.Turn = &turn
			}
			want := *c.Expected
			if want.ChunkIDs == nil {
				want.ChunkIDs = []string{}
			}
			if want.Scores == nil {
				want.Scores = []float64{}
			}
			if want.UsedChunkIDs == nil {
				want.UsedChunkIDs = []string{}
			}
			want.check(t, got)
		})
	}
}

type sink struct{ batches []ptrace.Traces }

func (s *sink) Capabilities() consumer.Capabilities { return consumer.Capabilities{} }
func (s *sink) ConsumeTraces(_ context.Context, td ptrace.Traces) error {
	s.batches = append(s.batches, td)
	return nil
}

func toPdata(t *testing.T, spans []turnSpan) ptrace.Traces {
	t.Helper()
	td := ptrace.NewTraces()
	rs := td.ResourceSpans().AppendEmpty()
	rs.Resource().Attributes().PutStr("service.name", "vector-agent")
	out := rs.ScopeSpans().AppendEmpty().Spans()
	var trace pcommon.TraceID
	raw, _ := hex.DecodeString(traceHex)
	copy(trace[:], raw)
	id := func(h string) (b [8]byte) {
		d, err := hex.DecodeString(h)
		if err != nil {
			t.Fatal(err)
		}
		copy(b[:], d)
		return b
	}
	for _, s := range spans {
		sp := out.AppendEmpty()
		sp.SetTraceID(trace)
		sp.SetSpanID(id(s.SpanID))
		if s.ParentID != "" {
			sp.SetParentSpanID(id(s.ParentID))
		}
		sp.SetName(s.Name)
		sp.SetEndTimestamp(pcommon.Timestamp(s.EndNS))
		if s.RemoteParent {
			sp.SetFlags(parentIsRemoteMask)
		}
		attrs := map[string]any{}
		for k, v := range s.Attributes {
			attrs[k] = native(v)
		}
		if err := sp.Attributes().FromRaw(attrs); err != nil {
			t.Fatal(err)
		}
	}
	return td
}

func strSlice(m pcommon.Map, key string) []string {
	out := []string{}
	if v, ok := m.Get(key); ok {
		for i := 0; i < v.Slice().Len(); i++ {
			out = append(out, v.Slice().At(i).Str())
		}
	}
	return out
}

// TestUsageTurnVectorsProcessor sends the vector spans through the processor (pdata in, usage span
// out, the batch forwarded untouched) and reads the emitted `ctxflow.usage` span.
func TestUsageTurnVectorsProcessor(t *testing.T) {
	var f turnFile
	load(t, "usage-turns.json", &f)
	for _, c := range f.Cases {
		if skipForCollector(c) || c.Truncated {
			continue // truncation is driven by the byte limit, covered by the evaluate test
		}
		t.Run(c.Name, func(t *testing.T) {
			cfg := createDefaultConfig().(*Config)
			cfg.Threshold = c.threshold(f.DefaultThreshold)
			cfg.HMACKey = testKey
			next := &sink{}
			p := newUsageProcessor(processor.Settings{TelemetrySettings: component.TelemetrySettings{Logger: zap.NewNop()}}, cfg, next)
			now := time.Now()
			p.now = func() time.Time { return now }
			in := toPdata(t, c.Spans)
			if err := p.ConsumeTraces(context.Background(), in); err != nil {
				t.Fatal(err)
			}
			if len(next.batches) != 1 || next.batches[0].SpanCount() != len(c.Spans) {
				t.Fatal("the batch was not forwarded as it came")
			}
			p.emit(context.Background(), p.sweep(now.Add(cfg.IdleTimeout)))
			// Like the SDK: no span without an answer, nor for a turn that retrieved nothing.
			if c.Expected == nil || (c.Expected.ExpectedRetrievals == 0 && len(c.Expected.ChunkIDs) == 0) {
				if len(next.batches) != 1 {
					t.Fatal("a usage span was emitted for a turn without an answer or retrieval")
				}
				return
			}
			if len(next.batches) != 2 || next.batches[1].SpanCount() != 1 {
				t.Fatalf("expected one usage span, got %d batches", len(next.batches))
			}
			rs := next.batches[1].ResourceSpans().At(0)
			if v, _ := rs.Resource().Attributes().Get("service.name"); v.Str() != "vector-agent" {
				t.Error("the usage span lost the resource of the turn")
			}
			s := rs.ScopeSpans().At(0).Spans().At(0)
			a := s.Attributes()
			if s.Name() != "ctxflow.usage" {
				t.Errorf("name %q", s.Name())
			}
			parent := s.ParentSpanID()
			got := turnExpected{
				ParentSpanID: hex.EncodeToString(parent[:]),
				ChunkIDs:     strSlice(a, attrChunkIDs), UsedChunkIDs: strSlice(a, attrUsedChunkIDs),
				Scores: []float64{},
			}
			if v, ok := a.Get(attrScores); ok {
				for i := 0; i < v.Slice().Len(); i++ {
					got.Scores = append(got.Scores, v.Slice().At(i).Double())
				}
			}
			get := func(k string) pcommon.Value { v, _ := a.Get(k); return v }
			got.Threshold = get(attrThreshold).Double()
			got.Complete = get(attrComplete).Bool()
			got.ExpectedRetrievals = int(get(attrExpectedRetr).Int())
			got.FoundRetrievals = int(get(attrFoundRetr).Int())
			if get(attrMethod).Str() != Method {
				t.Error("wrong method")
			}
			if v, ok := a.Get(sessionID); ok {
				got.SessionID = strp(v.Str())
			}
			if v, ok := a.Get(userID); ok {
				got.UserID = strp(v.Str())
			}
			if v, ok := a.Get(turnKey); ok {
				turn := v.Int()
				got.Turn = &turn
			}
			if s.Status().Code() == ptrace.StatusCodeError != !got.Complete {
				t.Errorf("status %v with complete=%v", s.Status().Code(), got.Complete)
			}
			want := *c.Expected
			want.ChunkIDs = pseudonyms(want.ChunkIDs)
			want.UsedChunkIDs = pseudonyms(want.UsedChunkIDs)
			if want.Scores == nil {
				want.Scores = []float64{}
			}
			want.check(t, got)
		})
	}
}

// pseudonyms maps ids to their keyed pseudonyms (the usage span never carries a raw id).
func pseudonyms(ids []string) []string {
	out := []string{}
	for _, id := range ids {
		out = append(out, Pseudonym(id, []byte(testKey)))
	}
	return out
}

type pseudonymFile struct {
	Pseudonym struct {
		Key       string  `json:"key"`
		KeyID     string  `json:"key_id"`
		NoKeyHash *string `json:"no_key_hash"`
		Cases     []struct {
			ID   string `json:"id"`
			Hash string `json:"hash"`
		} `json:"cases"`
		Recognition []struct {
			ID        string `json:"id"`
			Pseudonym string `json:"pseudonym"`
		} `json:"recognition"`
	} `json:"pseudonym"`
}

// TestChunkIDPseudonymVectors: the pseudonym of an id is the same HMAC the SDK computes.
func TestChunkIDPseudonymVectors(t *testing.T) {
	var f pseudonymFile
	load(t, "chunk-id.json", &f)
	if f.Pseudonym.Key != testKey || len(f.Pseudonym.Cases) == 0 {
		t.Fatalf("unexpected vector header: %+v", f.Pseudonym)
	}
	for _, c := range f.Pseudonym.Cases {
		if got := Pseudonym(c.ID, []byte(f.Pseudonym.Key)); got != c.Hash {
			t.Errorf("%q: got %s, want %s", c.ID, got, c.Hash)
		}
	}
	if f.Pseudonym.NoKeyHash != nil || Pseudonym("any-id", nil) != "" {
		t.Error("without a key there is no pseudonym")
	}
	if got := KeyID([]byte(f.Pseudonym.Key)); got != f.Pseudonym.KeyID {
		t.Errorf("key id: got %s, want %s", got, f.Pseudonym.KeyID)
	}
	if len(f.Pseudonym.Recognition) == 0 {
		t.Fatal("no recognition cases")
	}
	for _, c := range f.Pseudonym.Recognition {
		if got := Pseudonym(c.ID, []byte(f.Pseudonym.Key)); got != c.Pseudonym {
			t.Errorf("recognition %q: got %s, want %s", c.ID, got, c.Pseudonym)
		}
	}
}

// TestDocumentIDPatternsMatchTheRegistry: the id key regexes are the generated ones (`idKeys`),
// and so are our chunk id and content hash keys (`ctxflowIdKeys`, `contentHashKeys`).
func TestDocumentIDPatternsMatchTheRegistry(t *testing.T) {
	var f struct {
		IDKeys []struct {
			Regex string `json:"regex"`
		} `json:"idKeys"`
		CtxflowIDKeys      []string            `json:"ctxflowIdKeys"`
		ContentHashKeys    []string            `json:"contentHashKeys"`
		ContentHashSources map[string][]string `json:"contentHashSources"`
	}
	raw, err := os.ReadFile(filepath.Join(conformanceDir, "..", "schema", "content-keys.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, &f); err != nil {
		t.Fatal(err)
	}
	var generated []string
	for _, k := range f.IDKeys {
		generated = append(generated, k.Regex)
	}
	sort.Strings(generated)
	got := append([]string(nil), DocumentIDPatterns...)
	sort.Strings(got)
	if !reflect.DeepEqual(got, generated) {
		t.Fatalf("id key patterns differ from the registry:\n got  %v\n want %v", got, generated)
	}
	if !reflect.DeepEqual(CtxflowIDKeys, f.CtxflowIDKeys) {
		t.Errorf("CtxflowIDKeys differ from the registry: %v, want %v", CtxflowIDKeys, f.CtxflowIDKeys)
	}
	if !reflect.DeepEqual(ContentHashKeys, f.ContentHashKeys) {
		t.Errorf("ContentHashKeys differ from the registry: %v, want %v", ContentHashKeys, f.ContentHashKeys)
	}
	if !reflect.DeepEqual(ContentHashSources, f.ContentHashSources) {
		t.Errorf("ContentHashSources differ from the registry: %v, want %v", ContentHashSources, f.ContentHashSources)
	}
}

// TestTextHashVectors: the keyed text hash (the custody collector recomputes item hashes with it)
// matches the shared vectors, normalization included.
func TestTextHashVectors(t *testing.T) {
	var f struct {
		Key   string `json:"key"`
		Cases []struct {
			Text       string  `json:"text"`
			Normalized string  `json:"normalized"`
			Hash       *string `json:"hash"`
		} `json:"cases"`
	}
	load(t, "text-hash.json", &f)
	for _, c := range f.Cases {
		want := ""
		if c.Hash != nil {
			want = *c.Hash
		}
		if NormalizeText(c.Text) != c.Normalized || TextHash(c.Text, []byte(f.Key)) != want {
			t.Errorf("%q: normalized %q, hash %s; want %q, %s",
				c.Text, NormalizeText(c.Text), TextHash(c.Text, []byte(f.Key)), c.Normalized, want)
		}
	}
}
