package idprocessor

import (
	"encoding/json"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"go.opentelemetry.io/collector/pdata/pcommon"

	usage "github.com/OscarRoLlo/ctxflow-edge/collector/processors/usageprocessor"
)

// Our own attributes (ADR-013 in the custody config, whatever the app's SDK mode). An app with
// `CTXFLOW_CUSTODY=off` (ADR-014) or code of its own sends chunk ids as stored and hashes that can
// be plain sha256 of the text. On a span without the SDK markers:
//   - every chunk id in CtxflowIDKeys becomes its pseudonym (the same HMAC as the document ids, so
//     the joins hold);
//   - `ctxflow.retrieval.item_hashes` is recomputed (keyed) from the document texts of the span,
//     when they are there and match it one to one, and the data and action hashes from their
//     source text (ContentHashSources) when it is on the span; every other content hash is removed;
//   - a content-derived label (`h:<12 hex>` in `ctxflow.source_id` / `ctxflow.source_version`,
//     on the span or in document metadata) becomes `h:` + the first 12 hex of its HMAC, and
//     `ctxflow.source_hash` in document metadata is removed.
// Source texts on the span always win: item and data/action hashes are recomputed (keyed) even on a
// marked span. A span the SDK marked keeps its other keyed values only with the shape of an HMAC
// (ids and hashes: 64 lowercase hex); like the id marker, the hashes marker is trusted as set by
// the app's SDK, so a forged marker can pass a raw 64-hex value but nothing of another shape.

var (
	labelShape = regexp.MustCompile(`^h:[0-9a-f]{12}$`)
	docField   = regexp.MustCompile(`^retrieval\.documents\.([0-9]+)\.document\.(.+)$`)
	labelKeys  = []string{"ctxflow.source_id", "ctxflow.source_version"}
)

const (
	itemHashesKey = "ctxflow.retrieval.item_hashes"
	sourceHashKey = "ctxflow.source_hash"
	genAIDocsKey  = "gen_ai.retrieval.documents"
)

// marks reads the SDK markers of a span: ids already keyed, hashes already keyed.
func marks(a pcommon.Map) (ids, hashes bool) {
	ids = marked(a, IDsMarker)
	return ids, ids || marked(a, HashesMarker)
}

// rewriteOwnIDs pseudonymizes our chunk id attributes (a string or a list of strings) of m.
func rewriteOwnIDs(m pcommon.Map, key []byte, done bool) {
	for _, k := range usage.CtxflowIDKeys {
		v, ok := m.Get(k)
		if !ok {
			continue
		}
		if v.Type() != pcommon.ValueTypeSlice {
			if p := ownID(v.AsRaw(), key, done); p != "" {
				m.PutStr(k, p)
			} else {
				m.Remove(k)
			}
			continue
		}
		raw := v.Slice().AsRaw()
		out := m.PutEmptySlice(k)
		for _, item := range raw {
			out.AppendEmpty().SetStr(ownID(item, key, done)) // "" keeps the position
		}
	}
}

func ownID(v any, key []byte, done bool) string {
	if done {
		if s, ok := v.(string); ok && pseudonymShape.MatchString(s) {
			return s
		}
		return ""
	}
	return usage.Pseudonym(usage.AsID(v), key)
}

// rewriteHashes applies the hash and label rules to m. Hashes with their source text on the span
// are always recomputed (keyed: the value the SDK would send). Otherwise, on a span the SDK marked
// keyed (`keyed`) a hash stays only with the shape of an HMAC (64 lowercase hex; the marker is
// trusted as set by the app's SDK, as for ids) and labels stay; on an unmarked span the hash is
// removed and an `h:` label pseudonymized.
func rewriteHashes(m pcommon.Map, key []byte, isSpan, keyed bool) {
	recomputed := map[string]bool{itemHashesKey: isSpan && recomputeItemHashes(m, key)}
	if isSpan {
		for k, sources := range usage.ContentHashSources {
			recomputed[k] = recomputeFromSource(m, k, sources, key)
		}
	}
	for _, k := range usage.ContentHashKeys {
		if recomputed[k] {
			continue
		}
		if keyed {
			keepHashShape(m, k)
		} else {
			m.Remove(k)
		}
	}
	if !keyed {
		for _, k := range labelKeys {
			if v, ok := m.Get(k); ok && v.Type() == pcommon.ValueTypeStr {
				m.PutStr(k, relabel(v.Str(), key))
			}
		}
	}
	var meta []string
	m.Range(func(k string, _ pcommon.Value) bool {
		if k == "metadata" || strings.HasSuffix(k, ".document.metadata") {
			meta = append(meta, k)
		}
		return true
	})
	for _, k := range meta {
		v, _ := m.Get(k)
		switch v.Type() {
		case pcommon.ValueTypeStr:
			var obj map[string]any
			if json.Unmarshal([]byte(v.Str()), &obj) != nil || obj == nil {
				continue
			}
			rewriteMetadata(obj, key, keyed)
			if out, err := json.Marshal(obj); err == nil {
				m.PutStr(k, string(out))
			}
		case pcommon.ValueTypeMap:
			obj := v.Map().AsRaw()
			rewriteMetadata(obj, key, keyed)
			_ = m.PutEmptyMap(k).FromRaw(obj)
		}
	}
}

// keepHashShape keeps hash `k` only where it has the shape of an HMAC ("" keeps a list position).
func keepHashShape(m pcommon.Map, k string) {
	v, ok := m.Get(k)
	if !ok {
		return
	}
	if v.Type() == pcommon.ValueTypeStr {
		if !pseudonymShape.MatchString(v.Str()) {
			m.Remove(k)
		}
		return
	}
	if v.Type() != pcommon.ValueTypeSlice {
		m.Remove(k)
		return
	}
	raw := v.Slice().AsRaw()
	out := m.PutEmptySlice(k)
	for _, item := range raw {
		s, _ := item.(string)
		if !pseudonymShape.MatchString(s) {
			s = ""
		}
		out.AppendEmpty().SetStr(s)
	}
}

// relabel replaces a content-derived label `h:<12 hex>` by `h:` and 12 hex of its HMAC.
func relabel(v string, key []byte) string {
	if !labelShape.MatchString(v) {
		return v
	}
	p := usage.Pseudonym(v, key)
	if p == "" {
		return "unversioned"
	}
	return "h:" + p[:12]
}

// rewriteMetadata applies the rules to document metadata. Metadata a keyed ingest wrote carries
// `ctxflow.custody.hashes=hmac` itself and counts as keyed, like a marked span.
func rewriteMetadata(obj map[string]any, key []byte, keyed bool) {
	keyed = keyed || obj[HashesMarker] == IDsMarkerHMAC
	if keyed {
		if h, ok := obj[sourceHashKey].(string); ok && !pseudonymShape.MatchString(h) {
			delete(obj, sourceHashKey)
		}
		return
	}
	delete(obj, sourceHashKey)
	for _, lk := range labelKeys {
		if lv, ok := obj[lk].(string); ok {
			obj[lk] = relabel(lv, key)
		}
	}
}

// recomputeFromSource replaces the hash `k` by the keyed hash of the first source text present on
// the span (the SDK's rule); false (the caller removes it) without the hash, a source or a key.
func recomputeFromSource(m pcommon.Map, k string, sources []string, key []byte) bool {
	if _, ok := m.Get(k); !ok {
		return false
	}
	for _, src := range sources {
		v, ok := m.Get(src)
		if !ok || v.Type() != pcommon.ValueTypeStr {
			continue
		}
		h := usage.TextHash(v.Str(), key)
		if h == "" {
			return false
		}
		m.PutStr(k, h)
		return true
	}
	return false
}

// recomputeItemHashes replaces `ctxflow.retrieval.item_hashes` by the keyed hash of each item's
// text, in the order of the SDK's item identity (`retrieval.documents.N.document.*` by N, else
// `gen_ai.retrieval.documents`). False (the caller removes it) when there is no key, no text list
// or the lengths differ.
func recomputeItemHashes(m pcommon.Map, key []byte) bool {
	v, ok := m.Get(itemHashesKey)
	if !ok || v.Type() != pcommon.ValueTypeSlice || len(key) == 0 {
		return false
	}
	texts := itemTexts(m)
	if len(texts) != v.Slice().Len() || allEmpty(texts) { // no text on the span (custody upstream)
		return false
	}
	out := m.PutEmptySlice(itemHashesKey)
	for _, t := range texts {
		h := ""
		if t != "" {
			h = usage.TextHash(t, key)
		}
		out.AppendEmpty().SetStr(h)
	}
	return true
}

func allEmpty(texts []string) bool {
	for _, t := range texts {
		if t != "" {
			return false
		}
	}
	return true
}

// itemTexts is the text of each returned item ("" when none), nil when the span lists no items.
func itemTexts(m pcommon.Map) []string {
	byIndex := map[int]string{}
	m.Range(func(k string, v pcommon.Value) bool {
		sub := docField.FindStringSubmatch(k)
		if sub == nil {
			return true
		}
		i, err := strconv.Atoi(sub[1])
		if err != nil {
			return true
		}
		text := byIndex[i]
		if sub[2] == "content" {
			text = usage.AsText(v.AsRaw())
		}
		byIndex[i] = text
		return true
	})
	if len(byIndex) > 0 {
		idx := make([]int, 0, len(byIndex))
		for i := range byIndex {
			idx = append(idx, i)
		}
		sort.Ints(idx)
		texts := make([]string, len(idx))
		for n, i := range idx {
			texts[n] = byIndex[i]
		}
		return texts
	}
	return genAITexts(m)
}

func genAITexts(m pcommon.Map) []string {
	v, ok := m.Get(genAIDocsKey)
	if !ok {
		return nil
	}
	var list []any
	switch v.Type() {
	case pcommon.ValueTypeStr:
		if json.Unmarshal([]byte(v.Str()), &list) != nil {
			return nil
		}
	case pcommon.ValueTypeSlice:
		list = v.Slice().AsRaw()
	default:
		return nil
	}
	texts := make([]string, len(list))
	for i, e := range list {
		if d, ok := e.(map[string]any); ok {
			texts[i] = usage.AsText(d["content"])
			if texts[i] == "" {
				texts[i] = usage.AsText(d["text"])
			}
		}
	}
	return texts
}
