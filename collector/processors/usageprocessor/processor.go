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
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/noop"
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
	strippedWarnEvery = 5 * time.Minute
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
	once    sync.Once
	ctx     context.Context
	cancel  context.CancelFunc

	reported         bufferStats
	lastStrippedWarn time.Time
	mEvaluated       metric.Int64Counter
	mNotEvaluated    metric.Int64Counter
	mEvicted         metric.Int64Counter
	mDroppedTTL      metric.Int64Counter
	mLate            metric.Int64Counter
}

func newUsageProcessor(set processor.Settings, cfg *Config, next consumer.Traces) *usageProcessor {
	var meter metric.Meter = noop.NewMeterProvider().Meter(scopeName)
	if set.MeterProvider != nil {
		meter = set.MeterProvider.Meter(scopeName)
	}
	counter := func(name, desc string) metric.Int64Counter {
		c, err := meter.Int64Counter(name, metric.WithDescription(desc))
		if err != nil {
			c, _ = noop.NewMeterProvider().Meter(scopeName).Int64Counter(name)
		}
		return c
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &usageProcessor{
		cfg: cfg, next: next, logger: set.Logger, now: time.Now,
		buf: newTraceBuffer(cfg), scored: newMemory(),
		stop: make(chan struct{}), done: make(chan struct{}), ctx: ctx, cancel: cancel,
		mEvaluated:    counter("ctxflow_usage_evaluated", "Traces scored (a usage span was emitted)"),
		mNotEvaluated: counter("ctxflow_usage_not_evaluated", "Traces reported as not evaluated (no text)"),
		mEvicted:      counter("ctxflow_usage_evicted", "Traces evicted for size and never scored"),
		mDroppedTTL:   counter("ctxflow_usage_dropped_ttl", "Traces without a root dropped after the ttl"),
		mLate:         counter("ctxflow_usage_late_spans", "Spans that arrived after their trace was scored or dropped"),
	}
}

// Capabilities: the processor only reads the data.
func (p *usageProcessor) Capabilities() consumer.Capabilities {
	return consumer.Capabilities{MutatesData: false}
}

// Start launches the sweeper that scores the traces that settled.
func (p *usageProcessor) Start(context.Context, component.Host) error {
	p.started = true
	if p.cfg.IDs == IDsHMAC && len(p.cfg.HMACKey) == 0 && p.cfg.Enabled {
		p.logger.Warn("usage: no hmac_key (CTXFLOW_HMAC_KEY): chunk ids cannot be pseudonymized, so no usage span is emitted")
	}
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
			p.emit(p.ctx, p.sweep(p.now()))
		}
	}
}

// Shutdown stops the sweeper (also when ctx expires first) and scores what is still buffered
// (traces without a root are incomplete). Safe to call more than once.
func (p *usageProcessor) Shutdown(ctx context.Context) error {
	p.once.Do(func() {
		if p.started {
			close(p.stop)
			select {
			case <-p.done:
			case <-ctx.Done():
				p.cancel() // the sweeper stops emitting; it exits on its own
			}
		}
		p.mu.Lock()
		ready := p.buf.drain()
		p.flushStats()
		p.mu.Unlock()
		p.emit(ctx, p.evaluateAll(ready))
	})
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

// seen is one span of a batch, extracted without the lock.
type seen struct {
	traceID  string
	rec      SpanRecord
	usage    bool // the span is a `ctxflow.usage` span
	res      *pcommon.Resource
	resBytes int
}

func resourceBytes(r pcommon.Resource) int {
	n := recordOverhead
	r.Attributes().Range(func(k string, v pcommon.Value) bool {
		n += len(k) + len(v.AsString())
		return true
	})
	return n
}

func (p *usageProcessor) record(td ptrace.Traces) {
	var items []seen
	rss := td.ResourceSpans()
	for i := 0; i < rss.Len(); i++ {
		rs := rss.At(i)
		var res *pcommon.Resource
		resBytes := 0
		for j := 0; j < rs.ScopeSpans().Len(); j++ {
			ss := rs.ScopeSpans().At(j)
			spans := ss.Spans()
			for k := 0; k < spans.Len(); k++ {
				s := spans.At(k)
				if s.TraceID().IsEmpty() || s.SpanID().IsEmpty() {
					continue
				}
				tid, sid := s.TraceID(), s.SpanID()
				it := seen{traceID: hex.EncodeToString(tid[:])}
				if s.Name() == usageSpanName {
					it.usage = true
					items = append(items, it)
					continue
				}
				it.rec = Extract(RawSpan{
					TraceID: it.traceID, SpanID: hex.EncodeToString(sid[:]),
					ParentID:     parentHex(s),
					EndNS:        uint64(s.EndTimestamp()),
					Name:         s.Name(),
					RemoteParent: s.Flags()&parentIsRemoteMask != 0,
					Scope:        ss.Scope().Name(),
					Attrs:        attrsFromMap(s.Attributes()),
				})
				if res == nil {
					c := pcommon.NewResource()
					rs.Resource().CopyTo(c)
					res, resBytes = &c, resourceBytes(c)
				}
				it.res, it.resBytes = res, resBytes
				items = append(items, it)
			}
		}
	}
	now := p.now()
	stripped := 0
	p.mu.Lock()
	for i := range items {
		it := &items[i]
		switch {
		case it.usage: // already scored (by an SDK): never again
			p.scored.add(it.traceID)
			p.buf.forget(it.traceID)
		case p.scored.has(it.traceID):
		default:
			if it.rec.ContentStripped && !it.rec.SDK {
				stripped++
			}
			p.buf.add(it.traceID, &it.rec, it.res, it.resBytes, now)
		}
	}
	warnFull := p.buf.stats.droppedCapacity > 0
	warnStripped := stripped > 0 && (p.lastStrippedWarn.IsZero() || now.Sub(p.lastStrippedWarn) >= strippedWarnEvery)
	if warnStripped {
		p.lastStrippedWarn = now
	}
	p.flushStats()
	p.mu.Unlock()
	if warnFull {
		p.warn.Do(func() {
			p.logger.Warn("usage buffer is full: the oldest traces are dropped and never scored; raise max_traces/max_bytes (logged once)")
		})
	}
	if warnStripped {
		p.logger.Warn("spans arrive without text (stripped before the collector): usage is not evaluated for them; send the text to the collector (CTXFLOW_CUSTODY=collector in apps with the ctxflow SDK)")
	}
}

func parentHex(s ptrace.Span) string {
	if s.ParentSpanID().IsEmpty() {
		return ""
	}
	parent := s.ParentSpanID()
	return hex.EncodeToString(parent[:])
}

// flushStats adds the buffer counters that grew since the last call to the metrics (lock held).
func (p *usageProcessor) flushStats() {
	cur := p.buf.stats
	ctx := context.Background()
	p.mEvicted.Add(ctx, int64(cur.droppedCapacity-p.reported.droppedCapacity))
	p.mDroppedTTL.Add(ctx, int64(cur.droppedTTL-p.reported.droppedTTL))
	p.mLate.Add(ctx, int64(cur.lateSpans-p.reported.lateSpans))
	p.reported = cur
}

// sweep takes the traces ready at now out of the buffer and evaluates them.
func (p *usageProcessor) sweep(now time.Time) []ptrace.Traces {
	p.mu.Lock()
	ready := p.buf.popReady(now)
	p.flushStats()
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

// exportID returns how a chunk id leaves in the usage span: as stored (IDsPlain) or as its keyed
// pseudonym (IDsHMAC). It is nil when no id may leave (IDsHMAC without a key).
func (p *usageProcessor) exportID() func(string) string {
	if p.cfg.IDs == IDsPlain {
		return func(id string) string { return id }
	}
	key := []byte(p.cfg.HMACKey)
	if len(key) == 0 {
		return nil
	}
	return func(id string) string { return Pseudonym(id, key) }
}

// build evaluates a trace and returns its usage span, if it has one.
func (p *usageProcessor) build(r readyTrace) (ptrace.Traces, bool) {
	st := r.state
	usage := Evaluate(st.id, st.records, r.root, p.cfg.Threshold, st.truncated)
	exportID := p.exportID()
	if no := NotEvaluatedNoText(st.id, st.records, r.root, usage); no != nil {
		p.mNotEvaluated.Add(p.ctx, 1)
		return newSpan(st.id, no.Anchor, st.resource, no.Identity, func(a pcommon.Map) {
			a.PutStr(attrNotEvaluated, notEvaluatedNoTxt)
			a.PutInt(attrSkippedItems, int64(no.SkippedItems))
		}, ""), true
	}
	if usage == nil || exportID == nil || (usage.ExpectedRetrievals == 0 && len(usage.Items) == 0) {
		return ptrace.Traces{}, false // hmac without a key: no chunk id may leave; no retrieval: nothing to score (as the SDK)
	}
	status := ""
	if !usage.Complete {
		status = "usage incomplete"
	}
	p.mEvaluated.Add(p.ctx, 1)
	return newSpan(st.id, usage.Anchor, st.resource, usage.Identity, func(a pcommon.Map) {
		ids := a.PutEmptySlice(attrChunkIDs)
		scores := a.PutEmptySlice(attrScores)
		used := a.PutEmptySlice(attrUsedChunkIDs)
		for _, it := range usage.Items {
			ids.AppendEmpty().SetStr(exportID(it.ID))
			scores.AppendEmpty().SetDouble(it.Score)
			if it.Used {
				used.AppendEmpty().SetStr(exportID(it.ID))
			}
		}
		if p.cfg.IDs == IDsHMAC { // already keyed: the custody_ids step must not hash them again
			a.PutStr(IDsMarker, MarkerHMAC)
		}
		a.PutStr(attrMethod, Method)
		a.PutDouble(attrThreshold, usage.Threshold)
		a.PutBool(attrComplete, usage.Complete)
		a.PutInt(attrExpectedRetr, int64(usage.ExpectedRetrievals))
		a.PutInt(attrFoundRetr, int64(usage.FoundRetrievals))
	}, status), true
}

// newSpan builds a one-span trace: a child of (and linked to) the anchor, in its resource.
func newSpan(traceID string, anchor *SpanRecord, res *pcommon.Resource, id Identity, fill func(pcommon.Map), errStatus string) ptrace.Traces {
	td := ptrace.NewTraces()
	rs := td.ResourceSpans().AppendEmpty()
	if res != nil {
		res.CopyTo(rs.Resource())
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
