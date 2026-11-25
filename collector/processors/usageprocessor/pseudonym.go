package usageprocessor

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"regexp"
	"strconv"
)

// DocumentIDPatterns are the regexes of the attribute keys that hold the id of a document in the
// customer's store, as generated into `content-keys.json` (`idKeys`) from the semconv registry
// (OpenInference documents, OpenLLMetry `db.query.result.id` / `db.search.result.id`). A test
// asserts that this list equals the generated one.
var DocumentIDPatterns = []string{
	`^input\.documents\.[^.]+\.document\.id$`,
	`^output\.documents\.[^.]+\.document\.id$`,
	`^retrieval\.documents\.[^.]+\.document\.id$`,
	`^reranker\.input_documents\.[^.]+\.document\.id$`,
	`^reranker\.output_documents\.[^.]+\.document\.id$`,
	`^db\.query\.result\.id$`,
	`^db\.search\.result\.id$`,
}

// documentIDKeys is the compiled list.
var documentIDKeys = func() []*regexp.Regexp {
	out := make([]*regexp.Regexp, len(DocumentIDPatterns))
	for i, p := range DocumentIDPatterns {
		out[i] = regexp.MustCompile(p)
	}
	return out
}()

// IsDocumentIDKey reports whether an attribute key holds a document id.
func IsDocumentIDKey(key string) bool {
	for _, re := range documentIDKeys {
		if re.MatchString(key) {
			return true
		}
	}
	return false
}

// AsID is the one id rule of the SDK (`as_id`): a non-empty string as stored (no trimming), an
// integer as its decimal digits; a boolean, a float or anything else is no id ("").
func AsID(v any) string {
	switch x := v.(type) {
	case string:
		return x
	case int64:
		return strconv.FormatInt(x, 10)
	case json.Number:
		if _, err := strconv.ParseInt(x.String(), 10, 64); err == nil {
			return x.String()
		}
	}
	return ""
}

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
