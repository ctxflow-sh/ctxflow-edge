package usageprocessor

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"sync"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.uber.org/zap"
)

const (
	sweepEvery        = 500 * time.Millisecond
	scopeName         = "ctxflow_collector.usage"
	attrChunkIDs      = "ctxflow.usage.chunk_ids"
	attrScores        = "ctxflow.usage.scores"
	attrUsedChunkIDs  = "ctxflow.usage.used_chunk_ids"
	attrMethod        = "ctxflow.usage.method"
	attrThreshold     = "ctxflow.usage.threshold"
	attrComplete      = "ctxflow.usage.complete"
	attrExpectedRetr  = "ctxflow.usage.expected_retrievals"
	attrFoundRetr     = "ctxflow.usage.found_retrievals"
	attrNotEvaluated  = "ctxflow.usage.not_evaluated"
	attrSkippedItems  = "ctxflow.usage.skipped_items"
	notEvaluatedNoTxt = "no_text"
)

// usageProcessor buffers compact records of the spans it sees (never the spans), forwards the
// batch untouched at once, and emits one `ctxflow.usage` span per scored trace into the same
// pipeline (so the custody chain after it handles it like any other span).
type usageProcessor struct {
	cfg    *Config
	next   consumer.Traces
	logger *zap.Logger
	now    func() time.Time

	mu     sync.Mutex
	buf    *traceBuffer
	scored *memory // traces that already carry a usage span (an SDK scored them)

	stop chan struct{}
	done chan struct{}
	warn sync.Once

	started bool
}

func newUsageProcessor(set processor.Settings, cfg *Config, next consumer.Traces) *usageProcessor {
	return &usageProcessor{
		cfg: cfg, next: next, logger: set.Logger, now: time.Now,
		buf: newTraceBuffer(cfg), scored: newMemory(),
		stop: make(chan struct{}), done: make(chan struct{}),
	}
}

// Capabilities: the processor only reads the data.
func (p *usageProcessor) Capabilities() consumer.Capabilities {
	return consumer.Capabilities{MutatesData: false}
}

// Start launches the sweeper that scores the traces that settled.
func (p *usageProcessor) Start(context.Context, component.Host) error {
	p.started = true
	go p.run()
	return nil
}

func (p *usageProcessor) run() {
	defer close(p.done)
	ticker := time.NewTicker(sweepEvery)
	defer ticker.Stop()
	for {
		select {
		case <-p.stop:
			return
		case <-ticker.C:
			p.emit(context.Background(), p.sweep(p.now()))
		}
	}
}

// Shutdown stops the sweeper and scores what is still buffered (traces without a root are
// incomplete).
func (p *usageProcessor) Shutdown(ctx context.Context) error {
	if p.started {
		close(p.stop)
		select {
		case <-p.done:
		case <-ctx.Done():
		}
	}
	p.mu.Lock()
	ready := p.buf.drain()
	p.mu.Unlock()
	p.emit(ctx, p.evaluateAll(ready))
	return nil
}

// ConsumeTraces records the spans (before anything downstream can change them) and forwards the
// batch as it came.
func (p *usageProcessor) ConsumeTraces(ctx context.Context, td ptrace.Traces) error {
	if p.cfg.Enabled {
		p.record(td)
	}
	return p.next.ConsumeTraces(ctx, td)
}

func (p *usageProcessor) record(td ptrace.Traces) {
	now := p.now()
	rss := td.ResourceSpans()
	p.mu.Lock()
	defer p.mu.Unlock()
	for i := 0; i < rss.Len(); i++ {
		rs := rss.At(i)
		var res *pcommon.Resource
		for j := 0; j < rs.ScopeSpans().Len(); j++ {
			spans := rs.ScopeSpans().At(j).Spans()
			for k := 0; k < spans.Len(); k++ {
				s := spans.At(k)
				if s.TraceID().IsEmpty() || s.SpanID().IsEmpty() {
					continue
				}
				tid, sid := s.TraceID(), s.SpanID()
				traceID := hex.EncodeToString(tid[:])
				if s.Name() == usageSpanName { // already scored (by an SDK): never again
					p.scored.add(traceID)
					p.buf.forget(traceID)
					continue
				}
				if p.scored.has(traceID) {
					continue
				}
				rec := Extract(RawSpan{
					TraceID: traceID, SpanID: hex.EncodeToString(sid[:]),
					ParentID:     parentHex(s),
					EndNS:        uint64(s.EndTimestamp()),
					Name:         s.Name(),
					RemoteParent: s.Flags()&parentIsRemoteMask != 0,
					Attrs:        attrsFromMap(s.Attributes()),
				})
				if res == nil {
					c := pcommon.NewResource()
					rs.Resource().CopyTo(c)
					res = &c
				}
				rec.Resource = res
				p.buf.add(traceID, &rec, now)
			}
		}
	}
	p.noteDrops()
}

func parentHex(s ptrace.Span) string {
	if s.ParentSpanID().IsEmpty() {
		return ""
	}
	parent := s.ParentSpanID()
	return hex.EncodeToString(parent[:])
}

// noteDrops warns once when the buffer starts to evict traces (caller holds the lock).
func (p *usageProcessor) noteDrops() {
	if p.buf.stats.droppedCapacity > 0 {
		p.warn.Do(func() {
			p.logger.Warn("usage buffer is full: the oldest traces are dropped and never scored; raise max_traces/max_bytes (logged once)")
		})
	}
}

// sweep takes the traces ready at now out of the buffer and evaluates them.
func (p *usageProcessor) sweep(now time.Time) []ptrace.Traces {
	p.mu.Lock()
	ready := p.buf.popReady(now)
	p.mu.Unlock()
	return p.evaluateAll(ready)
}

func (p *usageProcessor) evaluateAll(ready []readyTrace) []ptrace.Traces {
	var out []ptrace.Traces
	for _, r := range ready {
		if td, ok := p.build(r); ok {
			out = append(out, td)
		}
	}
	return out
}

func (p *usageProcessor) emit(ctx context.Context, batches []ptrace.Traces) {
	for _, td := range batches {
		if err := p.next.ConsumeTraces(ctx, td); err != nil {
			p.logger.Error("emitting a usage span failed", zap.Error(err))
		}
	}
}

// build evaluates a trace and returns its usage span, if it has one.
func (p *usageProcessor) build(r readyTrace) (ptrace.Traces, bool) {
	st := r.state
	usage := Evaluate(st.id, st.records, r.root, p.cfg.Threshold, st.truncated)
	if no := NotEvaluatedNoText(st.id, st.records, r.root, usage); no != nil {
		return newSpan(st.id, no.Anchor, no.Identity, func(a pcommon.Map) {
			a.PutStr(attrNotEvaluated, notEvaluatedNoTxt)
			a.PutInt(attrSkippedItems, int64(no.SkippedItems))
		}, ""), true
	}
	if usage == nil {
		return ptrace.Traces{}, false
	}
	status := ""
	if !usage.Complete {
		status = "usage incomplete"
	}
	return newSpan(st.id, usage.Anchor, usage.Identity, func(a pcommon.Map) {
		ids := a.PutEmptySlice(attrChunkIDs)
		scores := a.PutEmptySlice(attrScores)
		used := a.PutEmptySlice(attrUsedChunkIDs)
		for _, it := range usage.Items {
			ids.AppendEmpty().SetStr(it.ID)
			scores.AppendEmpty().SetDouble(it.Score)
			if it.Used {
				used.AppendEmpty().SetStr(it.ID)
			}
		}
		a.PutStr(attrMethod, Method)
		a.PutDouble(attrThreshold, usage.Threshold)
		a.PutBool(attrComplete, usage.Complete)
		a.PutInt(attrExpectedRetr, int64(usage.ExpectedRetrievals))
		a.PutInt(attrFoundRetr, int64(usage.FoundRetrievals))
	}, status), true
}

// newSpan builds a one-span trace: a child of (and linked to) the anchor, in its resource.
func newSpan(traceID string, anchor *SpanRecord, id Identity, fill func(pcommon.Map), errStatus string) ptrace.Traces {
	td := ptrace.NewTraces()
	rs := td.ResourceSpans().AppendEmpty()
	if anchor.Resource != nil {
		anchor.Resource.CopyTo(rs.Resource())
	}
	ss := rs.ScopeSpans().AppendEmpty()
	ss.Scope().SetName(scopeName)
	s := ss.Spans().AppendEmpty()
	s.SetName(usageSpanName)
	s.SetKind(ptrace.SpanKindInternal)
	tid, _ := hex.DecodeString(traceID)
	sid, _ := hex.DecodeString(anchor.SpanID)
	var trace pcommon.TraceID
	copy(trace[:], tid)
	var parent pcommon.SpanID
	copy(parent[:], sid)
	var own pcommon.SpanID
	_, _ = rand.Read(own[:])
	s.SetTraceID(trace)
	s.SetParentSpanID(parent)
	s.SetSpanID(own)
	end := pcommon.Timestamp(anchor.EndNS)
	if end == 0 {
		end = pcommon.NewTimestampFromTime(time.Now())
	}
	s.SetStartTimestamp(end)
	s.SetEndTimestamp(end)
	link := s.Links().AppendEmpty()
	link.SetTraceID(trace)
	link.SetSpanID(parent)
	attrs := s.Attributes()
	fill(attrs)
	if id.SessionID != "" {
		attrs.PutStr(sessionID, id.SessionID)
		attrs.PutStr(conversationID, id.SessionID)
	}
	if id.UserID != "" {
		attrs.PutStr(userID, id.UserID)
	}
	if id.HasTurn {
		attrs.PutInt(turnKey, id.Turn)
	}
	if errStatus != "" {
		s.Status().SetCode(ptrace.StatusCodeError)
		s.Status().SetMessage(errStatus)
	}
	return td
}
