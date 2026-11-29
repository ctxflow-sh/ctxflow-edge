package usageprocessor

import "strings"

// TurnUsage is the result for one turn: ids and scores only, no text.
type TurnUsage struct {
	TraceID            string
	ParentSpanID       string
	Identity           Identity
	Items              []ItemScore
	Threshold          float64
	Complete           bool
	ExpectedRetrievals int
	FoundRetrievals    int
	Anchor             *SpanRecord // the span the usage span hangs from (its resource is reused)
}

// FindRoot is the turn's root: empty parent or remote-parent flag, else an `agent.turn` span;
// the one that ended last (the first of equals). A span whose parent has not arrived is not a root.
func FindRoot(records []*SpanRecord) *SpanRecord {
	var pool []*SpanRecord
	for _, r := range records {
		if r.ParentID == "" || r.RemoteParent {
			pool = append(pool, r)
		}
	}
	if len(pool) == 0 {
		for _, r := range records {
			if r.IsAgent {
				pool = append(pool, r)
			}
		}
	}
	return lastEnded(pool, func(*SpanRecord) bool { return true })
}

func lastEnded(records []*SpanRecord, keep func(*SpanRecord) bool) *SpanRecord {
	var best *SpanRecord
	for _, r := range records {
		if keep(r) && (best == nil || r.EndNS > best.EndNS) {
			best = r
		}
	}
	return best
}

func isJSON(s string) bool {
	t := strings.TrimLeftFunc(s, isSpace)
	return strings.HasPrefix(t, "{") || strings.HasPrefix(t, "[")
}

// pickAnswer: a plain-text `output.value` of a non-CHAIN root wins (a CHAIN root's is often a
// framework repr such as `StopEvent(result=...)`); else the output of the last model span; else
// a JSON root output; else the `output.value` of the span that ended last.
func pickAnswer(records []*SpanRecord, root *SpanRecord) string {
	if root != nil && root.OutputValue != "" && !root.IsChain && !isJSON(root.OutputValue) {
		return root.OutputValue
	}
	if llm := lastEnded(records, func(r *SpanRecord) bool { return r.LLMAnswer != "" }); llm != nil {
		return llm.LLMAnswer
	}
	if root != nil && root.OutputValue != "" {
		return root.OutputValue
	}
	if last := lastEnded(records, func(r *SpanRecord) bool { return r.OutputValue != "" }); last != nil {
		return last.OutputValue
	}
	return ""
}

// TurnIdentity is the first value found per identity field, looking at the root first.
func TurnIdentity(records []*SpanRecord, root *SpanRecord) Identity {
	ordered := records
	if root != nil {
		ordered = append([]*SpanRecord{root}, records...)
	}
	var id Identity
	for _, r := range ordered {
		if id.SessionID == "" {
			id.SessionID = r.Identity.SessionID
		}
		if id.UserID == "" {
			id.UserID = r.Identity.UserID
		}
		if !id.HasTurn && r.Identity.HasTurn {
			id.Turn, id.HasTurn = r.Identity.Turn, true
		}
	}
	return id
}

// MergeDocs keeps one doc per id in first-seen order; a later duplicate only fills a missing text.
func MergeDocs(docs []Doc) []Doc {
	index := map[string]int{}
	var merged []Doc
	for _, d := range docs {
		if i, ok := index[d.ID]; ok {
			if merged[i].Text == "" {
				merged[i].Text = d.Text
			}
			continue
		}
		index[d.ID] = len(merged)
		merged = append(merged, d)
	}
	return merged
}

func allDocs(records []*SpanRecord) []Doc {
	var docs []Doc
	for _, r := range records {
		docs = append(docs, r.Docs...)
	}
	return MergeDocs(docs)
}

// Evaluate scores the retrieved items of a turn against its answer. It returns nil when there is
// no answer text. The turn is complete when a root was seen, nothing was truncated and every
// expected retrieval and item has text.
func Evaluate(traceID string, records []*SpanRecord, root *SpanRecord, threshold float64, truncated bool) *TurnUsage {
	answer := pickAnswer(records, root)
	anchor := root
	if anchor == nil {
		anchor = lastEnded(records, func(*SpanRecord) bool { return true })
	}
	if answer == "" || anchor == nil {
		return nil
	}
	docs := allDocs(records)
	var scorable []Doc
	for _, d := range docs {
		if d.Text != "" {
			scorable = append(scorable, d)
		}
	}
	retrievals, found := 0, 0
	for _, r := range records {
		if !r.IsRetrieval {
			continue
		}
		retrievals++
		ok := len(r.Docs) == 0
		for _, d := range r.Docs {
			ok = ok || d.Text != ""
		}
		if ok {
			found++
		}
	}
	return &TurnUsage{
		TraceID: traceID, ParentSpanID: anchor.SpanID,
		Identity:  TurnIdentity(records, root),
		Items:     scoreItems(answer, scorable, threshold),
		Threshold: threshold,
		Complete: root != nil && !truncated && found >= retrievals &&
			len(scorable) == len(docs),
		ExpectedRetrievals: retrievals, FoundRetrievals: found,
		Anchor: anchor,
	}
}
