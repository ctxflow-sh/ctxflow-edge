// Package idprocessor replaces the id of every retrieved document in the span attributes by its
// keyed pseudonym (HMAC-SHA256 under CTXFLOW_HMAC_KEY, as the SDK does), in place, and removes it
// when there is no key: a raw chunk id can derive from the text and never leaves the collector.
// It applies the same rule to our own chunk id attributes and keeps only keyed content hashes
// (see own.go). It is part of the custody config.
package idprocessor

import (
	"context"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/config/configopaque"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.opentelemetry.io/collector/processor/processorhelper"

	usage "github.com/OscarRoLlo/ctxflow-edge/collector/processors/usageprocessor"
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

// legacyMarkers are the span and metadata markers of earlier builds (keyed values now carry the
// key id): never exported.
var legacyMarkers = []string{"ctxflow.custody.ids", "ctxflow.custody.hashes"}

// Pseudonymize rewrites the document and chunk id attributes and the content hashes of spans,
// span events and links.
func Pseudonymize(td ptrace.Traces, key []byte) {
	rss := td.ResourceSpans()
	for i := 0; i < rss.Len(); i++ {
		rewrite(rss.At(i).Resource().Attributes(), key) // edge case: a document id in a resource attribute
		sss := rss.At(i).ScopeSpans()
		for j := 0; j < sss.Len(); j++ {
			spans := sss.At(j).Spans()
			for k := 0; k < spans.Len(); k++ {
				s := spans.At(k)
				// Keyed values carry the key id (`k:<key id>:...`): they are kept as they are, so a
				// value the SDK already keyed is never hashed again (ADR-014).
				maps := []pcommon.Map{s.Attributes()}
				for e := 0; e < s.Events().Len(); e++ {
					maps = append(maps, s.Events().At(e).Attributes())
				}
				for l := 0; l < s.Links().Len(); l++ {
					maps = append(maps, s.Links().At(l).Attributes())
				}
				for _, m := range maps {
					for _, marker := range legacyMarkers { // markers of earlier builds: never exported
						m.Remove(marker)
					}
				}
				for n, m := range maps {
					rewriteHashes(m, key, n == 0) // first: hashes use the raw texts
					rewrite(m, key)
					rewriteOwnIDs(m, key)
				}
			}
		}
	}
}

// rewrite replaces the document ids of m by their pseudonyms (an id already keyed stays).
func rewrite(m pcommon.Map, key []byte) {
	var ids []string
	m.Range(func(k string, _ pcommon.Value) bool {
		if usage.IsDocumentIDKey(k) {
			ids = append(ids, k)
		}
		return true
	})
	for _, k := range ids {
		v, _ := m.Get(k)
		if p := usage.Pseudonym(usage.AsID(v.AsRaw()), key); p != "" {
			m.PutStr(k, p)
		} else {
			m.Remove(k)
		}
	}
}
