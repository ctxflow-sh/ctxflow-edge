package idprocessor

import (
	"strings"
	"testing"

	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"

	usage "github.com/OscarRoLlo/ctxflow-edge/collector/processors/usageprocessor"
)

func traceWith() (ptrace.Traces, ptrace.Span) {
	td := ptrace.NewTraces()
	s := td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans().AppendEmpty()
	a := s.Attributes()
	a.PutStr("retrieval.documents.0.document.id", "refund-policy#0")
	a.PutInt("reranker.output_documents.3.document.id", 42)
	a.PutStr("reranker.input_documents.0.document.id", "kb/Café.md:3")
	a.PutStr("input.documents.1.document.id", "x")
	a.PutBool("output.documents.1.document.id", true) // a boolean is no id: removed
	a.PutDouble("input.documents.2.document.id", 1.5) // a float is no id: removed
	a.PutStr("retrieval.documents.0.document.score", "0.9")
	a.PutStr("ctxflow.source_id", "kept")
	ev := s.Events().AppendEmpty()
	ev.Attributes().PutStr("retrieval.documents.0.document.id", "in-event")
	ev.Attributes().PutStr("db.query.result.id", "qid")
	ev.Attributes().PutStr("db.search.result.id", "sid")
	return td, s
}

func TestDocumentIDsArePseudonymizedInPlaceOrRemoved(t *testing.T) {
	key := []byte("ctxflow-test-hmac-key")
	td, s := traceWith()
	Pseudonymize(td, key)
	want := map[string]string{
		"retrieval.documents.0.document.id":       usage.Pseudonym("refund-policy#0", key),
		"reranker.output_documents.3.document.id": usage.Pseudonym("42", key),
		"reranker.input_documents.0.document.id":  usage.Pseudonym("kb/Café.md:3", key),
		"input.documents.1.document.id":           usage.Pseudonym("x", key),
	}
	for k, v := range want {
		got, ok := s.Attributes().Get(k)
		if !ok || got.Str() != v || !usage.IsKeyed(v, key, 64) {
			t.Errorf("%s = %v, want %s", k, got.AsRaw(), v)
		}
	}
	if _, ok := s.Attributes().Get("output.documents.1.document.id"); ok {
		t.Error("an id that is not a string or an int was kept")
	}
	if v, _ := s.Attributes().Get("retrieval.documents.0.document.score"); v.Str() != "0.9" {
		t.Error("another document attribute changed")
	}
	if v, _ := s.Attributes().Get("ctxflow.source_id"); v.Str() != "kept" {
		t.Error("an unrelated key changed")
	}
	ev, _ := s.Events().At(0).Attributes().Get("retrieval.documents.0.document.id")
	if ev.Str() != usage.Pseudonym("in-event", key) {
		t.Error("the id in a span event was not pseudonymized")
	}
	for k, id := range map[string]string{"db.query.result.id": "qid", "db.search.result.id": "sid"} {
		if v, _ := s.Events().At(0).Attributes().Get(k); v.Str() != usage.Pseudonym(id, key) {
			t.Errorf("%s was not pseudonymized", k)
		}
	}
}

func TestDocumentIDsAreRemovedWithoutKey(t *testing.T) {
	td, s := traceWith()
	Pseudonymize(td, nil)
	s.Attributes().Range(func(k string, _ pcommon.Value) bool {
		if usage.IsDocumentIDKey(k) {
			t.Errorf("%s survived without a key", k)
		}
		return true
	})
	if _, ok := s.Events().At(0).Attributes().Get("retrieval.documents.0.document.id"); ok {
		t.Error("the id in a span event survived without a key")
	}
}

func TestKeyedIDsAreKeptAndEverythingElseIsPseudonymized(t *testing.T) {
	key := []byte("ctxflow-test-hmac-key")
	already := usage.Pseudonym("doc", key)                                      // k:<key id>:<64 hex>
	raw64 := "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08" // a raw sha256-shaped id
	td := ptrace.NewTraces()
	rs := td.ResourceSpans().AppendEmpty()
	rs.Resource().Attributes().PutStr("retrieval.documents.0.document.id", "resource-id")
	s := rs.ScopeSpans().AppendEmpty().Spans().AppendEmpty()
	s.Attributes().PutStr("ctxflow.custody.ids", "hmac") // the deprecated marker counts for nothing
	s.Attributes().PutStr("retrieval.documents.0.document.id", already)
	s.Attributes().PutStr("retrieval.documents.1.document.id", raw64)
	s.Attributes().PutStr("retrieval.documents.2.document.id", strings.ToUpper(already))
	s.Attributes().PutStr("retrieval.documents.3.document.id", already[:len(already)-1])
	ev := s.Events().AppendEmpty()
	ev.Attributes().PutStr("db.query.result.id", "raw-event-id")
	Pseudonymize(td, key)
	want := map[string]string{
		"retrieval.documents.0.document.id": already, // keyed with our key: never hashed twice
		"retrieval.documents.1.document.id": usage.Pseudonym(raw64, key),
		"retrieval.documents.2.document.id": usage.Pseudonym(strings.ToUpper(already), key),
		"retrieval.documents.3.document.id": usage.Pseudonym(already[:len(already)-1], key),
	}
	for k, v := range want {
		if got, _ := s.Attributes().Get(k); got.Str() != v {
			t.Errorf("%s = %s, want %s", k, got.Str(), v)
		}
	}
	if v, _ := ev.Attributes().Get("db.query.result.id"); v.Str() != usage.Pseudonym("raw-event-id", key) {
		t.Error("a raw id in an event was not pseudonymized")
	}
	if v, _ := rs.Resource().Attributes().Get("retrieval.documents.0.document.id"); v.Str() != usage.Pseudonym("resource-id", key) {
		t.Error("a document id in a resource attribute was not pseudonymized")
	}
	if usage.Pseudonym(already, []byte("another-key")) == already {
		t.Error("a value keyed with another key must be pseudonymized under this one")
	}
}
