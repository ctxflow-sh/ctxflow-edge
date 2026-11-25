package usageprocessor

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"strings"

	"golang.org/x/text/unicode/norm"
)

// Custody markers (registry `CUSTODY_IDS`, `CUSTODY_HASHES`). The ctxflow SDK sets IDsMarker to
// MarkerHMAC on a span whose ids are already keyed pseudonyms, and HashesMarker to MarkerHMAC on
// every span it exports with the customer key (its content hashes and `h:` labels are keyed).
// IDsMarker implies HashesMarker: only the SDK custody with a key sets it.
const (
	IDsMarker    = "ctxflow.custody.ids"
	HashesMarker = "ctxflow.custody.hashes"
	MarkerHMAC   = "hmac"
)

// CtxflowIDKeys are our attributes that hold chunk ids (registry `ids: true`) and ContentHashKeys
// those that hold a hash of text or document bytes (`content_hash: true`), as generated into
// `content-keys.json` (`ctxflowIdKeys`, `contentHashKeys`). A test asserts both lists.
var (
	CtxflowIDKeys = []string{
		"ctxflow.chunks.ids",
		"ctxflow.observe.chunk_id",
		"ctxflow.retrieval.item_ids",
		"ctxflow.usage.chunk_ids",
		"ctxflow.usage.used_chunk_ids",
	}
	ContentHashKeys = []string{
		"ctxflow.action.params_hash",
		"ctxflow.chunks.text_hashes",
		"ctxflow.data.query_hash",
		"ctxflow.data.result_hash",
		"ctxflow.observe.text_hash",
		"ctxflow.retrieval.item_hashes",
		"ctxflow.source_hash",
	}
	// ContentHashSources: a content hash of the text of another key on the same span (the first
	// present), as generated into `content-keys.json` (`contentHashSources`).
	ContentHashSources = map[string][]string{
		"ctxflow.action.params_hash": {"gen_ai.tool.call.arguments", "input.value"},
		"ctxflow.data.query_hash":    {"db.query.text", "db.statement"},
		"ctxflow.data.result_hash":   {"output.value"},
	}
)

// whiteSpace is Unicode White_Space as an explicit set (Go's \s is ASCII), as the SDK's
// normalize_text uses it.
func whiteSpace(r rune) bool {
	switch {
	case r >= 0x09 && r <= 0x0d, r == 0x20, r == 0x85, r == 0xa0, r == 0x1680,
		r >= 0x2000 && r <= 0x200a, r == 0x2028, r == 0x2029, r == 0x202f, r == 0x205f, r == 0x3000:
		return true
	}
	return false
}

// NormalizeText is the SDK's normalize_text: Unicode NFC, every run of White_Space as one space,
// trimmed. Case is kept.
func NormalizeText(text string) string {
	var b strings.Builder
	space := false
	for _, r := range norm.NFC.String(text) {
		if whiteSpace(r) {
			space = true
			continue
		}
		if space && b.Len() > 0 {
			b.WriteByte(' ')
		}
		space = false
		b.WriteRune(r)
	}
	return b.String()
}

// TextHash is the SDK's keyed text_hash: HMAC-SHA256 (hex) under key of the UTF-8 bytes of the
// normalized text. "" without a key or when nothing is left after normalization.
func TextHash(text string, key []byte) string {
	normalized := NormalizeText(text)
	if len(key) == 0 || normalized == "" {
		return ""
	}
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(normalized))
	return hex.EncodeToString(mac.Sum(nil))
}
