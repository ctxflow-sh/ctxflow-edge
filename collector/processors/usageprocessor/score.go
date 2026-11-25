package usageprocessor

import (
	"strconv"
	"strings"
	"unicode"

	"golang.org/x/text/unicode/norm"
)

// Method is the usage method written on the span (`ctxflow.usage.method`).
const Method = "lexical-overlap-v1"

// DefaultThreshold is the score at or above which an item counts as used.
const DefaultThreshold = 0.2

const shingleSize = 3 // words per shingle

// ItemScore is the score of one retrieved item. Used is Score >= threshold.
type ItemScore struct {
	ID    string
	Score float64
	Used  bool
}

// words lowercases, strips accents (NFKD, drops combining marks) and splits into runs of [a-z0-9].
// Combining marks are removed before splitting, so they never separate a word.
func words(text string) []string {
	plain := norm.NFKD.String(strings.ToLower(text))
	var out []string
	var cur strings.Builder
	flush := func() {
		if cur.Len() > 0 {
			out = append(out, cur.String())
			cur.Reset()
		}
	}
	for _, r := range plain {
		switch {
		case r >= 'a' && r <= 'z', r >= '0' && r <= '9':
			cur.WriteRune(r)
		case norm.NFKD.PropertiesString(string(r)).CCC() != 0:
			// combining mark: dropped, not a separator
		default:
			flush()
		}
	}
	flush()
	return out
}

// shingles returns every run of three consecutive words (the whole text if it is shorter).
func shingles(tokens []string) map[string]struct{} {
	out := map[string]struct{}{}
	if len(tokens) == 0 {
		return out
	}
	if len(tokens) <= shingleSize {
		out[strings.Join(tokens, " ")] = struct{}{}
		return out
	}
	for i := 0; i+shingleSize <= len(tokens); i++ {
		out[strings.Join(tokens[i:i+shingleSize], " ")] = struct{}{}
	}
	return out
}

// round4 rounds to 4 decimals with half-to-even on the exact double, like Python round(x, 4).
// strconv rounds the exact binary value correctly (ties to even), unlike math.Round.
func round4(x float64) float64 {
	r, err := strconv.ParseFloat(strconv.FormatFloat(x, 'f', 4, 64), 64)
	if err != nil {
		return x
	}
	return r
}

// scoreItems scores each (id, text) item against answer: the share of the answer's word 3-grams
// found in the item, rounded to 4 decimals.
func scoreItems(answer string, items []Doc, threshold float64) []ItemScore {
	ans := shingles(words(answer))
	out := make([]ItemScore, 0, len(items))
	for _, it := range items {
		score := 0.0
		if len(ans) > 0 {
			item := shingles(words(it.Text))
			hit := 0
			for s := range ans {
				if _, ok := item[s]; ok {
					hit++
				}
			}
			score = round4(float64(hit) / float64(len(ans)))
		}
		out = append(out, ItemScore{ID: it.ID, Score: score, Used: score >= threshold})
	}
	return out
}

// isSpace is the whitespace of Python's str.strip(): Unicode White_Space plus U+001C-U+001F.
// The SDK reference uses strip(), so blank detection must agree with it.
func isSpace(r rune) bool {
	return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f)
}

// AsText is the SDK's `_text` (retrieval item text): the string when it is not blank, else "".
func AsText(v any) string { return asText(v) }

// asText returns s when it has a non-blank value, else "".
func asText(v any) string {
	s, ok := v.(string)
	if !ok || strings.TrimFunc(s, isSpace) == "" {
		return ""
	}
	return s
}
