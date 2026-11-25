package usageprocessor

import (
	"container/list"
	"time"

	"go.opentelemetry.io/collector/pdata/pcommon"
)

const memorySize = 10_000 // ids of finished, dropped or already scored traces remembered

// memory is a bounded set of trace ids (oldest forgotten first).
type memory struct {
	order *list.List
	ids   map[string]*list.Element
}

func newMemory() *memory { return &memory{order: list.New(), ids: map[string]*list.Element{}} }

func (m *memory) has(id string) bool { _, ok := m.ids[id]; return ok }

func (m *memory) add(id string) {
	if e, ok := m.ids[id]; ok {
		m.order.MoveToBack(e)
		return
	}
	m.ids[id] = m.order.PushBack(id)
	for m.order.Len() > memorySize {
		front := m.order.Front()
		delete(m.ids, front.Value.(string))
		m.order.Remove(front)
	}
}

// traceState holds the records of one trace and the clocks that decide when it is ready.
type traceState struct {
	id         string
	firstSeen  time.Time
	lastUpdate time.Time
	records    []*SpanRecord
	index      map[string]int
	nbytes     int
	truncated  bool
	elem       *list.Element
	// resource of the trace (one copy, counted in nbytes); from a root candidate when one is seen.
	resource    *pcommon.Resource
	resBytes    int
	resFromRoot bool
}

// readyTrace is a trace taken out of the buffer; Root is nil when no turn root was seen.
type readyTrace struct {
	state *traceState
	root  *SpanRecord
}

// bufferStats are monotonic counters of the buffer.
type bufferStats struct {
	droppedCapacity, droppedTTL, lateSpans int
}

// traceBuffer groups span records by trace with limits on traces, bytes (total and per trace) and
// age. When a limit is hit the least recently updated trace is dropped (counted) and its later
// spans are ignored, so it never comes back as a partial turn. Not safe for concurrent use: the
// processor holds its lock.
type traceBuffer struct {
	cfg      *Config
	traces   map[string]*traceState
	order    *list.List // front = least recently updated
	nbytes   int
	finished *memory
	dropped  *memory
	stats    bufferStats
}

func newTraceBuffer(cfg *Config) *traceBuffer {
	return &traceBuffer{
		cfg: cfg, traces: map[string]*traceState{}, order: list.New(),
		finished: newMemory(), dropped: newMemory(),
	}
}

// add keeps rec; res (may be nil, resBytes its size) is the resource of the batch the span came in.
func (b *traceBuffer) add(traceID string, rec *SpanRecord, res *pcommon.Resource, resBytes int, now time.Time) {
	if b.finished.has(traceID) || b.dropped.has(traceID) {
		b.stats.lateSpans++
		return
	}
	st := b.traces[traceID]
	if st == nil {
		st = &traceState{id: traceID, firstSeen: now, index: map[string]int{}}
		st.elem = b.order.PushBack(st)
		b.traces[traceID] = st
	}
	b.order.MoveToBack(st.elem)
	st.lastUpdate = now
	b.store(st, rec)
	b.setResource(st, rec, res, resBytes)
	b.evict()
}

// setResource keeps one resource per trace: the first seen, replaced by the one of a root candidate.
func (b *traceBuffer) setResource(st *traceState, rec *SpanRecord, res *pcommon.Resource, resBytes int) {
	root := rec.ParentID == "" || rec.RemoteParent
	if res == nil || (st.resource != nil && (st.resFromRoot || !root)) {
		return
	}
	if st.nbytes+resBytes-st.resBytes > b.cfg.MaxTraceBytes {
		st.truncated = true // a resource that does not fit is not kept; the turn is incomplete
		return
	}
	b.nbytes += resBytes - st.resBytes
	st.nbytes += resBytes - st.resBytes
	st.resource, st.resBytes, st.resFromRoot = res, resBytes, root
}

// store keeps rec; past the per-trace cap its text is dropped and the trace is truncated.
func (b *traceBuffer) store(st *traceState, rec *SpanRecord) {
	if st.nbytes+rec.NBytes() > b.cfg.MaxTraceBytes {
		st.truncated = true
		rec.Docs, rec.LLMAnswer, rec.OutputValue = nil, "", ""
	}
	size := rec.NBytes()
	if i, ok := st.index[rec.SpanID]; ok {
		old := st.records[i]
		st.nbytes -= old.NBytes()
		b.nbytes -= old.NBytes()
		st.records[i] = rec
	} else {
		st.index[rec.SpanID] = len(st.records)
		st.records = append(st.records, rec)
	}
	st.nbytes += size
	b.nbytes += size
}

func (b *traceBuffer) evict() {
	for len(b.traces) > 0 && (len(b.traces) > b.cfg.MaxTraces || b.nbytes > b.cfg.MaxBytes) {
		st := b.order.Front().Value.(*traceState)
		b.release(st, b.dropped)
		b.stats.droppedCapacity++
	}
}

func (b *traceBuffer) release(st *traceState, into *memory) {
	b.order.Remove(st.elem)
	delete(b.traces, st.id)
	b.nbytes -= st.nbytes
	into.add(st.id)
}

// forget removes a trace without scoring it and ignores its later spans (it was scored upstream).
func (b *traceBuffer) forget(traceID string) {
	if st := b.traces[traceID]; st != nil {
		b.release(st, b.finished)
		return
	}
	b.finished.add(traceID)
}

// popReady removes and returns the traces ready at now: a root and `settle` without news, or
// `idle_timeout` without news. A trace past its TTL without a root is dropped, never scored.
func (b *traceBuffer) popReady(now time.Time) []readyTrace {
	var ready []readyTrace
	for e := b.order.Front(); e != nil; {
		st := e.Value.(*traceState)
		e = e.Next()
		quiet := now.Sub(st.lastUpdate)
		var root *SpanRecord
		if quiet >= b.cfg.Settle {
			root = FindRoot(st.records)
		}
		expired := now.Sub(st.firstSeen) >= b.cfg.TTL
		if root == nil && quiet < b.cfg.IdleTimeout && !expired {
			continue
		}
		if expired && root == nil {
			b.release(st, b.dropped)
			b.stats.droppedTTL++
			continue
		}
		b.release(st, b.finished)
		ready = append(ready, readyTrace{st, root})
	}
	return ready
}

// drain removes every trace (shutdown); the ones without a root are incomplete.
func (b *traceBuffer) drain() []readyTrace {
	var out []readyTrace
	for e := b.order.Front(); e != nil; {
		st := e.Value.(*traceState)
		e = e.Next()
		out = append(out, readyTrace{st, FindRoot(st.records)})
		b.release(st, b.finished)
	}
	return out
}
