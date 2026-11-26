// Package guardprocessor fails closed in the default (text passes) gateway config: spans that
// declare `ctxflow.custody.mode=collector` (on the resource, the scope or the span; case and
// surrounding spaces ignored) come from an app that relies on this collector to remove the
// content, so they are dropped, with a rate-limited warning that says to load the custody config.
// Spans of any other mode (`off`, `on`, none) pass untouched, and so do resources a custody
// collector already processed (`ctxflow.custody.applied=collector`: a chain custody collector ->
// default collector -> core).
package guardprocessor

import (
	"context"
	"strings"
	"sync"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.opentelemetry.io/collector/processor/processorhelper"
	"go.uber.org/zap"
)

// ModeKey is the resource attribute (registry `CUSTODY_MODE`) and ModeCollector its value that
// asks for custody in the collector.
const (
	ModeKey       = "ctxflow.custody.mode"
	AppliedKey    = "ctxflow.custody.applied"
	ModeCollector = "collector"
	warnEvery     = time.Minute
)

// Type is the component type: `custody_guard`.
var Type = component.MustNewType("custody_guard")

// Config of the processor (no settings).
type Config struct{}

// NewFactory returns the factory of the processor (traces only).
func NewFactory() processor.Factory {
	return processor.NewFactory(Type, func() component.Config { return &Config{} },
		processor.WithTraces(createTraces, component.StabilityLevelDevelopment))
}

func createTraces(ctx context.Context, set processor.Settings, cfg component.Config, next consumer.Traces) (processor.Traces, error) {
	g := &guard{logger: set.Logger, now: time.Now}
	return processorhelper.NewTraces(ctx, set, cfg, next, func(_ context.Context, td ptrace.Traces) (ptrace.Traces, error) {
		g.warn(Drop(td))
		return td, nil
	}, processorhelper.WithCapabilities(consumer.Capabilities{MutatesData: true}))
}

// Drop removes the spans that declare custody in the collector; it returns how many it removed.
func Drop(td ptrace.Traces) int {
	dropped := 0
	td.ResourceSpans().RemoveIf(func(rs ptrace.ResourceSpans) bool {
		res := rs.Resource().Attributes()
		if isCollector(res, AppliedKey) {
			return false // a custody collector already removed the content
		}
		if isCollector(res, ModeKey) {
			dropped += countSpans(rs)
			return true
		}
		rs.ScopeSpans().RemoveIf(func(ss ptrace.ScopeSpans) bool {
			if isCollector(ss.Scope().Attributes(), ModeKey) {
				dropped += ss.Spans().Len()
				return true
			}
			ss.Spans().RemoveIf(func(s ptrace.Span) bool {
				drop := isCollector(s.Attributes(), ModeKey)
				if drop {
					dropped++
				}
				return drop
			})
			return ss.Spans().Len() == 0
		})
		return rs.ScopeSpans().Len() == 0
	})
	return dropped
}

// isCollector: attribute `key` says `collector` (any case, surrounding spaces ignored).
func isCollector(m pcommon.Map, key string) bool {
	v, ok := m.Get(key)
	return ok && strings.EqualFold(strings.TrimSpace(v.AsString()), ModeCollector)
}

func countSpans(rs ptrace.ResourceSpans) int {
	n := 0
	for i := 0; i < rs.ScopeSpans().Len(); i++ {
		n += rs.ScopeSpans().At(i).Spans().Len()
	}
	return n
}

type guard struct {
	logger  *zap.Logger
	now     func() time.Time
	mu      sync.Mutex
	last    time.Time
	pending int
}

// warn logs the dropped spans at most once a minute (the count since the last warning).
func (g *guard) warn(dropped int) {
	if dropped == 0 {
		return
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	g.pending += dropped
	if now := g.now(); g.last.IsZero() || now.Sub(g.last) >= warnEvery {
		g.logger.Warn("custody_guard: dropped spans of apps with CTXFLOW_CUSTODY=collector: this "+
			"collector runs the default config, which passes text to the core. Load the custody "+
			"config (--config generated/custody.yaml, /etc/ctxflow/custody.yaml in the image)",
			zap.Int("spans", g.pending))
		g.last, g.pending = now, 0
	}
}
