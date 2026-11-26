package usageprocessor

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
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

// KeyIDInput is the constant whose HMAC-SHA256 under the key gives the key id (registry
// `KEY_ID_INPUT`, ADR-014).
const KeyIDInput = "ctxflow.key-id.v1"

// KeyID is the id of a customer key: the first 8 hex of HMAC-SHA256(key, KeyIDInput).
func KeyID(key []byte) string {
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(KeyIDInput))
	return hex.EncodeToString(mac.Sum(nil))[:8]
}

// Keyed is the recognizable form of a value derived with the key: `k:<key id>:<hex>`.
func Keyed(key []byte, digestHex string) string {
	return "k:" + KeyID(key) + ":" + digestHex
}

// IsKeyed reports whether v is `k:<id of key>:<n lowercase hex>`: a value keyed with key, from any
// process (ADR-014). A forged prefix is inside the documented trust boundary.
func IsKeyed(v any, key []byte, n int) bool {
	s, ok := v.(string)
	if !ok || len(key) == 0 {
		return false
	}
	prefix := "k:" + KeyID(key) + ":"
	if !strings.HasPrefix(s, prefix) || len(s) != len(prefix)+n {
		return false
	}
	return lowerHex.MatchString(s[len(prefix):])
}

var lowerHex = regexp.MustCompile(`^[0-9a-f]+$`)

// Pseudonym is the pseudonym of a chunk id: `k:<key id>:` + HMAC-SHA256 under the customer key
// over the UTF-8 bytes of the id exactly as the store holds it (no normalization), lowercase hex.
// It is ctxflow_otel.text.id_hash. An id that already is a pseudonym under the key is returned as
// it is (never hashed twice). The empty string means "no pseudonym": no key, or no id.
func Pseudonym(id string, key []byte) string {
	if len(key) == 0 || id == "" {
		return ""
	}
	if IsKeyed(id, key, 64) {
		return id
	}
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(id))
	return Keyed(key, hex.EncodeToString(mac.Sum(nil)))
}
