package idprocessor

import (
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
	a.PutBool("output.documents.1.document.id", true) // not a string or an int: removed
	a.PutStr("retrieval.documents.0.document.score", "0.9")
	a.PutStr("ctxflow.chunks.ids", "kept")
	ev := s.Events().AppendEmpty()
	ev.Attributes().PutStr("retrieval.documents.0.document.id", "in-event")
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
		if !ok || got.Str() != v || len(v) != 64 {
			t.Errorf("%s = %v, want %s", k, got.AsRaw(), v)
		}
	}
	if _, ok := s.Attributes().Get("output.documents.1.document.id"); ok {
		t.Error("an id that is not a string or an int was kept")
	}
	if v, _ := s.Attributes().Get("retrieval.documents.0.document.score"); v.Str() != "0.9" {
		t.Error("another document attribute changed")
	}
	if v, _ := s.Attributes().Get("ctxflow.chunks.ids"); v.Str() != "kept" {
		t.Error("an unrelated key changed")
	}
	ev, _ := s.Events().At(0).Attributes().Get("retrieval.documents.0.document.id")
	if ev.Str() != usage.Pseudonym("in-event", key) {
		t.Error("the id in a span event was not pseudonymized")
	}
}

func TestDocumentIDsAreRemovedWithoutKey(t *testing.T) {
	td, s := traceWith()
	Pseudonymize(td, nil)
	s.Attributes().Range(func(k string, _ pcommon.Value) bool {
		if usage.DocumentIDKey.MatchString(k) {
			t.Errorf("%s survived without a key", k)
		}
		return true
	})
	if _, ok := s.Events().At(0).Attributes().Get("retrieval.documents.0.document.id"); ok {
		t.Error("the id in a span event survived without a key")
	}
}
