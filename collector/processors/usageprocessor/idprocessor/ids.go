// Package idprocessor replaces the id of every retrieved document in the span attributes by its
// keyed pseudonym (HMAC-SHA256 under CTXFLOW_HMAC_KEY, as the SDK does), in place, and removes it
// when there is no key: a raw chunk id can derive from the text and never leaves the collector.
// It applies the same rule to our own chunk id attributes and keeps only keyed content hashes
// (see own.go). It is part of the custody config.
package idprocessor

import (
	"context"
	"regexp"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/config/configopaque"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.opentelemetry.io/collector/processor/processorhelper"

	usage "github.com/OscarRoLlo/ctxflow-edge/collector/processors/usageprocessor"
)

// The SDK markers (see usageprocessor.IDsMarker).
const (
	IDsMarker     = usage.IDsMarker
	HashesMarker  = usage.HashesMarker
	IDsMarkerHMAC = usage.MarkerHMAC
)

// Type is the component type: `custody_ids`.
var Type = component.MustNewType("custody_ids")

// Config of the processor.
type Config struct {
	// HMACKey is the customer key (CTXFLOW_HMAC_KEY). Empty: the ids are removed.
	HMACKey configopaque.String `mapstructure:"hmac_key"`
}

// NewFactory returns the factory of the processor (traces only).
func NewFactory() processor.Factory {
	return processor.NewFactory(Type, func() component.Config { return &Config{} },
		processor.WithTraces(createTraces, component.StabilityLevelDevelopment))
}

func createTraces(ctx context.Context, set processor.Settings, cfg component.Config, next consumer.Traces) (processor.Traces, error) {
	key := []byte(cfg.(*Config).HMACKey)
	return processorhelper.NewTraces(ctx, set, cfg, next, func(_ context.Context, td ptrace.Traces) (ptrace.Traces, error) {
		Pseudonymize(td, key)
		return td, nil
	}, processorhelper.WithCapabilities(consumer.Capabilities{MutatesData: true}))
}

// Pseudonymize rewrites the document and chunk id attributes and the content hashes of spans,
// span events and links.
func Pseudonymize(td ptrace.Traces, key []byte) {
	rss := td.ResourceSpans()
	for i := 0; i < rss.Len(); i++ {
		rewrite(rss.At(i).Resource().Attributes(), key, false) // edge case: a document id in a resource attribute
		sss := rss.At(i).ScopeSpans()
		for j := 0; j < sss.Len(); j++ {
			spans := sss.At(j).Spans()
			for k := 0; k < spans.Len(); k++ {
				s := spans.At(k)
				// A span the SDK marked already carries pseudonyms: hashing again would break the
				// joins. Its id values must still be exactly 64 lowercase hex characters, else they
				// are dropped, so a forged marker cannot export a raw id.
				done, keyedHashes := marks(s.Attributes())
				maps := []pcommon.Map{s.Attributes()}
				for e := 0; e < s.Events().Len(); e++ {
					maps = append(maps, s.Events().At(e).Attributes())
				}
				for l := 0; l < s.Links().Len(); l++ {
					maps = append(maps, s.Links().At(l).Attributes())
				}
				for n, m := range maps {
					if !keyedHashes { // first: item hashes are recomputed from the raw texts
						rewriteHashes(m, key, n == 0)
					}
					rewrite(m, key, done)
					rewriteOwnIDs(m, key, done)
				}
			}
		}
	}
}

// marked: the span carries the SDK marker `name` (its ids, or its hashes, are already keyed).
// Only the marker counts, never the shape of a value (a raw sha256 is also 64 hex characters).
func marked(a pcommon.Map, name string) bool {
	v, ok := a.Get(name)
	return ok && v.Type() == pcommon.ValueTypeStr && v.Str() == IDsMarkerHMAC
}

var pseudonymShape = regexp.MustCompile(`^[0-9a-f]{64}$`)

// rewrite replaces the document ids of m by their pseudonyms. With done (the span is marked) the
// values are kept only if they have the shape of a pseudonym, and are never hashed again.
func rewrite(m pcommon.Map, key []byte, done bool) {
	var ids []string
	m.Range(func(k string, _ pcommon.Value) bool {
		if usage.IsDocumentIDKey(k) {
			ids = append(ids, k)
		}
		return true
	})
	for _, k := range ids {
		v, _ := m.Get(k)
		if done {
			if v.Type() != pcommon.ValueTypeStr || !pseudonymShape.MatchString(v.Str()) {
				m.Remove(k)
			}
			continue
		}
		if p := usage.Pseudonym(usage.AsID(v.AsRaw()), key); p != "" {
			m.PutStr(k, p)
		} else {
			m.Remove(k)
		}
	}
}
