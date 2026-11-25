package usageprocessor

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"regexp"
)

// DocumentIDKey matches the attribute keys that hold the id of a document in the customer's store
// (OpenInference retrieval and reranker documents, the input/output document lists, and the
// OpenLLMetry vector-store result ids `db.query.result.id` / `db.search.result.id`).
var DocumentIDKey = regexp.MustCompile(
	`^(?:(?:retrieval\.documents|reranker\.(?:input|output)_documents|(?:input|output)\.documents)\.[0-9]+\.document\.id|db\.(?:query|search)\.result\.id)$`)

// Pseudonym is the pseudonym of a chunk id: HMAC-SHA256 under the customer key over the UTF-8
// bytes of the id exactly as the store holds it (no normalization), lowercase hex. It is
// ctxflow_otel.text.id_hash. The empty string means "no pseudonym": no key, or no id.
func Pseudonym(id string, key []byte) string {
	if len(key) == 0 || id == "" {
		return ""
	}
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(id))
	return hex.EncodeToString(mac.Sum(nil))
}
