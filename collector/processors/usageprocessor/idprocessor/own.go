package idprocessor

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"go.opentelemetry.io/collector/pdata/pcommon"

	usage "github.com/OscarRoLlo/ctxflow-edge/collector/processors/usageprocessor"
)

// Our own attributes (ADR-013 in the custody config, whatever the app's SDK mode). A value keyed
// with the collector's key carries its key id (`k:<key id>:<hex>`, ADR-014) and stays as it is.
// Any other value:
//   - a chunk id in CtxflowIDKeys becomes its pseudonym (the same as the document ids, so the
//     joins hold);
//   - `ctxflow.retrieval.item_hashes` is recomputed (keyed) from the document texts of the span when
//     they are there and match it one to one, and the data and action hashes from their source text
//     (ContentHashSources); a hash with its source on the span is always recomputed (the value
//     equals the SDK's); every other content hash that is not keyed is removed;
//   - a content-derived label (`h:<12 hex>`, or `k:` of another key, in `ctxflow.source_id` /
//     `ctxflow.source_version`, on the span or in document metadata) becomes `k:<key id>:` + 12 hex
//     of its HMAC, and an unkeyed `ctxflow.source_hash` in document metadata is removed.
// Trust boundary: a value forged with our key id passes as keyed.

var (
	labelShape = regexp.MustCompile(`^(?:h:[0-9a-f]{12}|k:[0-9a-f]{8}:[0-9a-f]{12})$`)
	docField   = regexp.MustCompile(`^retrieval\.documents\.([0-9]+)\.document\.(.+)$`)
	labelKeys  = []string{"ctxflow.source_id", "ctxflow.source_version"}
)

const (
	itemHashesKey = "ctxflow.retrieval.item_hashes"
	sourceHashKey = "ctxflow.source_hash"
	genAIDocsKey  = "gen_ai.retrieval.documents"
)

// rewriteOwnIDs pseudonymizes our chunk id attributes (a string or a list of strings) of m.
func rewriteOwnIDs(m pcommon.Map, key []byte) {
	for _, k := range usage.CtxflowIDKeys {
		v, ok := m.Get(k)
		if !ok {
			continue
		}
		if v.Type() != pcommon.ValueTypeSlice {
			if p := ownID(v.AsRaw(), key); p != "" {
				m.PutStr(k, p)
			} else {
				m.Remove(k)
			}
			continue
		}
		raw := v.Slice().AsRaw()
		out := m.PutEmptySlice(k)
		for _, item := range raw {
			out.AppendEmpty().SetStr(ownID(item, key)) // "" keeps the position
		}
	}
}

func ownID(v any, key []byte) string {
	return usage.Pseudonym(usage.AsID(v), key)
}

// rewriteHashes applies the hash and label rules to m (see the file comment).
func rewriteHashes(m pcommon.Map, key []byte, isSpan bool) {
	recomputed := map[string]bool{itemHashesKey: isSpan && recomputeItemHashes(m, key)}
	if isSpan {
		for k, sources := range usage.ContentHashSources {
			recomputed[k] = recomputeFromSource(m, k, sources, key)
		}
	}
	for _, k := range usage.ContentHashKeys {
		if !recomputed[k] {
			keepKeyed(m, k, key)
		}
	}
	for _, k := range labelKeys {
		if v, ok := m.Get(k); ok && v.Type() == pcommon.ValueTypeStr {
			if label, ok := relabel(v.Str(), key); ok {
				m.PutStr(k, label)
			} else {
				m.Remove(k)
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
			rewriteMetadata(obj, key)
			if out, err := json.Marshal(obj); err == nil {
				m.PutStr(k, string(out))
			}
		case pcommon.ValueTypeMap:
			obj := v.Map().AsRaw()
			rewriteMetadata(obj, key)
			_ = m.PutEmptyMap(k).FromRaw(obj)
		}
	}
}

// keepKeyed keeps hash `k` only where it is keyed with key ("" keeps a list position; a list with
// no keyed value goes).
func keepKeyed(m pcommon.Map, k string, key []byte) {
	v, ok := m.Get(k)
	if !ok {
		return
	}
	if v.Type() == pcommon.ValueTypeStr {
		if !usage.IsKeyed(v.Str(), key, 64) {
			m.Remove(k)
		}
		return
	}
	if v.Type() != pcommon.ValueTypeSlice {
		m.Remove(k)
		return
	}
	raw := v.Slice().AsRaw()
	kept := make([]string, len(raw))
	found := false
	for i, item := range raw {
		if s, _ := item.(string); usage.IsKeyed(s, key, 64) {
			kept[i], found = s, true
		}
	}
	if !found { // nothing keyed: the attribute goes
		m.Remove(k)
		return
	}
	out := m.PutEmptySlice(k)
	for _, s := range kept {
		out.AppendEmpty().SetStr(s)
	}
}

// relabel replaces a content-derived label not keyed with key by `k:<key id>:` and 12 hex of its
// HMAC; a label keyed with key, and any other label, stay. Without a key such a label goes
// (false), as in the SDK (`seal.relabel`).
func relabel(v string, key []byte) (string, bool) {
	if !labelShape.MatchString(v) || usage.IsKeyed(v, key, 12) {
		return v, true
	}
	if len(key) == 0 {
		return "", false
	}
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(v))
	return usage.Keyed(key, hex.EncodeToString(mac.Sum(nil))[:12]), true
}

// rewriteMetadata applies the rules to document metadata: an unkeyed `ctxflow.source_hash` goes,
// labels are relabelled and the markers of earlier builds go.
func rewriteMetadata(obj map[string]any, key []byte) {
	for _, marker := range legacyMarkers {
		delete(obj, marker)
	}
	if !usage.IsKeyed(obj[sourceHashKey], key, 64) {
		delete(obj, sourceHashKey)
	}
	for _, lk := range labelKeys {
		if lv, ok := obj[lk].(string); ok {
			if label, keep := relabel(lv, key); keep {
				obj[lk] = label
			} else {
				delete(obj, lk)
			}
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
