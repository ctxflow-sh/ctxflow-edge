// Package idprocessor replaces the id of every retrieved document in the span attributes by its
// keyed pseudonym (HMAC-SHA256 under CTXFLOW_HMAC_KEY, as the SDK does), in place, and removes it
// when there is no key: a raw chunk id can derive from the text and never leaves the collector.
// It is part of the custody chain of the gateway pipeline.
package idprocessor

import (
	"context"
	"strconv"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/config/configopaque"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.opentelemetry.io/collector/processor/processorhelper"

	usage "github.com/OscarRoLlo/ctxflow-edge/collector/processors/usageprocessor"
)

// PseudonymizedMarker is the span attribute the ctxflow SDK sets when it has already replaced the
// ids of the span by their pseudonyms (registry key, set by ctxflow-otel custody).
const PseudonymizedMarker = "ctxflow.custody.ids_pseudonymized"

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
		rewrite(rss.At(i).Resource().Attributes(), key) // edge case: a document id in a resource attribute
		sss := rss.At(i).ScopeSpans()
		for j := 0; j < sss.Len(); j++ {
			spans := sss.At(j).Spans()
			for k := 0; k < spans.Len(); k++ {
				s := spans.At(k)
				if marked(s.Attributes()) {
					continue // the SDK already pseudonymized this span's ids: hashing again would break the joins
				}
				rewrite(s.Attributes(), key)
				for e := 0; e < s.Events().Len(); e++ {
					rewrite(s.Events().At(e).Attributes(), key)
				}
				for l := 0; l < s.Links().Len(); l++ {
					rewrite(s.Links().At(l).Attributes(), key)
				}
			}
		}
	}
}

// marked: the span carries the SDK marker that says its ids are already pseudonyms. Only the
// marker counts, never the shape of a value (a raw sha256 id is also 64 hex characters).
func marked(a pcommon.Map) bool {
	v, ok := a.Get(PseudonymizedMarker)
	return ok && v.Type() == pcommon.ValueTypeBool && v.Bool()
}

func rewrite(m pcommon.Map, key []byte) {
	var ids []string
	m.Range(func(k string, _ pcommon.Value) bool {
		if usage.DocumentIDKey.MatchString(k) {
			ids = append(ids, k)
		}
		return true
	})
	for _, k := range ids {
		v, _ := m.Get(k)
		raw := ""
		switch v.Type() {
		case pcommon.ValueTypeStr:
			raw = v.Str()
		case pcommon.ValueTypeInt:
			raw = strconv.FormatInt(v.Int(), 10)
		}
		if p := usage.Pseudonym(raw, key); p != "" {
			m.PutStr(k, p)
		} else {
			m.Remove(k)
		}
	}
}
