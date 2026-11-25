// Package idprocessor replaces the id of every retrieved document in the span attributes by its
// keyed pseudonym (HMAC-SHA256 under CTXFLOW_HMAC_KEY, as the SDK does), in place, and removes it
// when there is no key: a raw chunk id can derive from the text and never leaves the collector.
// It is part of the custody chain of the gateway pipeline.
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

// IDsMarker is the span attribute (registry `CUSTODY_IDS`) the ctxflow SDK sets to the string
// IDsMarkerHMAC when it has already replaced the ids of the span by their pseudonyms.
const (
	IDsMarker     = "ctxflow.custody.ids"
	IDsMarkerHMAC = "hmac"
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

// Pseudonymize rewrites the document id attributes of spans, span events and links.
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
				done := marked(s.Attributes())
				rewrite(s.Attributes(), key, done)
				for e := 0; e < s.Events().Len(); e++ {
					rewrite(s.Events().At(e).Attributes(), key, done)
				}
				for l := 0; l < s.Links().Len(); l++ {
					rewrite(s.Links().At(l).Attributes(), key, done)
				}
			}
		}
	}
}

// marked: the span carries the SDK marker that says its ids are already pseudonyms. Only the
// marker counts, never the shape of a value (a raw sha256 id is also 64 hex characters).
func marked(a pcommon.Map) bool {
	v, ok := a.Get(IDsMarker)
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
