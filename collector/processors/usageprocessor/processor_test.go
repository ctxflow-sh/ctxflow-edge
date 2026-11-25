package usageprocessor

import (
	"context"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.uber.org/zap"
)

const (
	testKey    = "ctxflow-test-hmac-key"
	answerText = "Refunds are accepted within 30 days of purchase. Standard shipping takes five days."
	docText    = "Refunds are accepted within 30 days of purchase with the original receipt."
)

type harness struct {
	p    *usageProcessor
	sink *sink
	now  time.Time
}

func newHarness(mutate func(*Config)) *harness {
	cfg := createDefaultConfig().(*Config)
	cfg.HMACKey = testKey
	if mutate != nil {
		mutate(cfg)
	}
	h := &harness{sink: &sink{}, now: time.Now()}
	h.p = newUsageProcessor(processor.Settings{TelemetrySettings: component.TelemetrySettings{Logger: zap.NewNop()}}, cfg, h.sink)
	h.p.now = func() time.Time { return h.now }
	return h
}

// send feeds one batch (its spans are forwarded and recorded).
func (h *harness) send(t *testing.T, td ptrace.Traces) {
	t.Helper()
	if err := h.p.ConsumeTraces(context.Background(), td); err != nil {
		t.Fatal(err)
	}
}

// settle moves the clock past idle_timeout and emits what is ready; returns the usage spans.
func (h *harness) settle() []ptrace.Span {
	h.now = h.now.Add(time.Hour)
	before := len(h.sink.batches)
	h.p.emit(context.Background(), h.p.sweep(h.now))
	var out []ptrace.Span
	for _, td := range h.sink.batches[before:] {
		rs := td.ResourceSpans()
		for i := 0; i < rs.Len(); i++ {
			spans := rs.At(i).ScopeSpans().At(0).Spans()
			for j := 0; j < spans.Len(); j++ {
				out = append(out, spans.At(j))
			}
		}
	}
	return out
}

// turn builds a trace: a root turn with an answer, a retrieval span with one document and, when
// stripped, custody markers instead of text.
func turn(n byte, scope string, mutate func(root, retrieval ptrace.Span)) ptrace.Traces {
	td := ptrace.NewTraces()
	rs := td.ResourceSpans().AppendEmpty()
	rs.Resource().Attributes().PutStr("service.name", "agent")
	ss := rs.ScopeSpans().AppendEmpty()
	ss.Scope().SetName(scope)
	root := ss.Spans().AppendEmpty()
	root.SetTraceID(pcommon.TraceID{n})
	root.SetSpanID(pcommon.SpanID{n, 1})
	root.SetName("agent.turn")
	root.SetEndTimestamp(900)
	root.Attributes().PutStr("output.value", answerText)
	ret := ss.Spans().AppendEmpty()
	ret.SetTraceID(pcommon.TraceID{n})
	ret.SetSpanID(pcommon.SpanID{n, 2})
	ret.SetParentSpanID(pcommon.SpanID{n, 1})
	ret.SetName("retrieval")
	ret.SetEndTimestamp(400)
	ret.Attributes().PutStr("retrieval.documents.0.document.id", "refund")
	ret.Attributes().PutStr("retrieval.documents.0.document.content", docText)
	if mutate != nil {
		mutate(root, ret)
	}
	return td
}

func strip(root, ret ptrace.Span) {
	root.Attributes().Remove("output.value")
	root.Attributes().PutStr("ctxflow.custody.len.output.value", "80")
	ret.Attributes().Remove("retrieval.documents.0.document.content")
	ret.Attributes().PutStr("ctxflow.custody.len.retrieval.documents.0.document.content", "74")
}

func complete(s ptrace.Span) (bool, bool) {
	v, ok := s.Attributes().Get(attrComplete)
	return v.Bool(), ok
}

// (1) An evicted or expired trace is never scored complete.
func TestEvictedAndExpiredTracesAreNeverScoredComplete(t *testing.T) {
	t.Run("count", func(t *testing.T) {
		h := newHarness(func(c *Config) { c.MaxTraces = 1 })
		h.send(t, turn(1, "x", nil))
		h.send(t, turn(2, "x", nil)) // evicts trace 1
		h.send(t, turn(1, "x", nil)) // late spans of the evicted trace are ignored
		spans := h.settle()
		for _, s := range spans {
			if tid := s.TraceID(); tid[0] == 1 {
				t.Fatalf("evicted trace 1 was scored (complete=%v)", s.Attributes().AsRaw()[attrComplete])
			}
		}
		if h.p.buf.stats.droppedCapacity < 1 {
			t.Fatal("no eviction counted")
		}
	})
	t.Run("bytes", func(t *testing.T) {
		h := newHarness(func(c *Config) { c.MaxBytes = 1500; c.MaxTraceBytes = 1500 })
		h.send(t, turn(1, "x", nil))
		h.send(t, turn(2, "x", nil))
		for _, s := range h.settle() {
			if tid := s.TraceID(); tid[0] == 1 {
				t.Fatal("evicted trace 1 was scored")
			}
		}
		if h.p.buf.stats.droppedCapacity < 1 {
			t.Fatal("no eviction counted")
		}
	})
	t.Run("per-trace cap marks the turn incomplete", func(t *testing.T) {
		h := newHarness(func(c *Config) { c.MaxTraceBytes = 700 })
		h.send(t, turn(1, "x", nil))
		for _, s := range h.settle() {
			if c, ok := complete(s); ok && c {
				t.Fatal("a truncated turn was scored complete")
			}
		}
	})
	t.Run("ttl without a root", func(t *testing.T) {
		h := newHarness(nil)
		orphan := turn(1, "x", func(root, _ ptrace.Span) {
			root.SetParentSpanID(pcommon.SpanID{9}) // parent never arrives: no root
			root.SetName("llm.call")
		})
		h.send(t, orphan)
		h.now = h.now.Add(h.p.cfg.TTL + time.Second)
		before := len(h.sink.batches)
		h.p.emit(context.Background(), h.p.sweep(h.now))
		if len(h.sink.batches) != before {
			t.Fatal("an expired trace was scored")
		}
		if h.p.buf.stats.droppedTTL != 1 {
			t.Fatalf("droppedTTL = %d", h.p.buf.stats.droppedTTL)
		}
	})
}

// (2) A trace that already carries a usage span is not scored again.
func TestTraceWithUsageSpanIsNotScoredAgain(t *testing.T) {
	for _, usageFirst := range []bool{false, true} {
		h := newHarness(nil)
		usage := turn(1, "x", func(root, ret ptrace.Span) {})
		// A third span named ctxflow.usage in the same trace, in the same or an earlier batch.
		marker := ptrace.NewTraces()
		sp := marker.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans().AppendEmpty()
		sp.SetTraceID(pcommon.TraceID{1})
		sp.SetSpanID(pcommon.SpanID{1, 3})
		sp.SetName(usageSpanName)
		if usageFirst {
			h.send(t, marker)
			h.send(t, usage)
		} else {
			h.send(t, usage)
			h.send(t, marker)
		}
		if got := h.settle(); len(got) != 0 {
			t.Fatalf("usageFirst=%v: %d usage spans emitted for a trace that has one", usageFirst, len(got))
		}
	}
}

// (3) no_text only for a third-party stripped trace, never for the ctxflow SDK.
func TestNotEvaluatedNoTextOnlyForThirdPartyTraces(t *testing.T) {
	notEvaluated := func(spans []ptrace.Span) int {
		n := 0
		for _, s := range spans {
			if v, ok := s.Attributes().Get(attrNotEvaluated); ok && v.Str() == notEvaluatedNoTxt {
				n++
			}
		}
		return n
	}
	third := newHarness(nil)
	third.send(t, turn(1, "openinference.instrumentation", strip))
	got := third.settle()
	if len(got) != 1 || notEvaluated(got) != 1 {
		t.Fatalf("third-party stripped trace: %d spans, %d no_text", len(got), notEvaluated(got))
	}
	if _, ok := got[0].Attributes().Get(attrScores); ok {
		t.Fatal("a not-evaluated span carries scores")
	}

	byScope := newHarness(nil)
	byScope.send(t, turn(1, "ctxflow_otel", strip))
	if got := byScope.settle(); len(got) != 0 {
		t.Fatalf("SDK scope: %d spans emitted", len(got))
	}

	byAttr := newHarness(nil)
	byAttr.send(t, turn(1, "x", func(root, ret ptrace.Span) {
		strip(root, ret)
		ret.Attributes().PutStr("ctxflow.retrieval.item_ids", "refund")
	}))
	if got := byAttr.settle(); len(got) != 0 {
		t.Fatalf("SDK attribute: %d spans emitted", len(got))
	}
}

// (4) Config.Validate rules.
func TestConfigValidate(t *testing.T) {
	cases := []struct {
		name   string
		mutate func(*Config)
		want   string // "" = valid, else a part of the error
	}{
		{"defaults", func(*Config) {}, ""},
		{"threshold zero", func(c *Config) { c.Threshold = 0 }, "threshold"},
		{"threshold above one", func(c *Config) { c.Threshold = 1.01 }, "threshold"},
		{"threshold one", func(c *Config) { c.Threshold = 1 }, ""},
		{"zero max_traces", func(c *Config) { c.MaxTraces = 0 }, "must be positive"},
		{"zero max_bytes", func(c *Config) { c.MaxBytes = 0 }, "must be positive"},
		{"zero max_trace_bytes", func(c *Config) { c.MaxTraceBytes = 0 }, "must be positive"},
		{"trace bytes above total", func(c *Config) { c.MaxTraceBytes = c.MaxBytes + 1 }, "max_trace_bytes must not exceed"},
		{"negative settle", func(c *Config) { c.Settle = -time.Second }, "settle"},
		{"idle below settle", func(c *Config) { c.IdleTimeout = c.Settle - time.Second }, "idle_timeout"},
		{"ttl below idle", func(c *Config) { c.TTL = c.IdleTimeout - time.Second }, "ttl"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cfg := createDefaultConfig().(*Config)
			c.mutate(cfg)
			err := cfg.Validate()
			switch {
			case c.want == "" && err != nil:
				t.Fatalf("unexpected error: %v", err)
			case c.want != "" && (err == nil || !strings.Contains(err.Error(), c.want)):
				t.Fatalf("error %v does not mention %q", err, c.want)
			}
		})
	}
}

// Without a key no chunk id may leave, so no scored usage span is emitted (as in the SDK).
func TestNoUsageSpanWithoutKey(t *testing.T) {
	h := newHarness(func(c *Config) { c.HMACKey = "" })
	h.send(t, turn(1, "x", nil))
	if got := h.settle(); len(got) != 0 {
		t.Fatalf("%d usage spans emitted without a key", len(got))
	}
}
