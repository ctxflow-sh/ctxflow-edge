// Package guardprocessor fails closed in the default (text passes) gateway config: spans whose
// resource declares `ctxflow.custody.mode=collector` come from an app that relies on this
// collector to remove the content, so they are dropped, with a rate-limited warning that says to
// load the custody config. Spans of any other mode (`off`, `on`, none) pass untouched.
package guardprocessor

import (
	"context"
	"sync"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/processor"
	"go.opentelemetry.io/collector/processor/processorhelper"
	"go.uber.org/zap"
)

// ModeKey is the resource attribute (registry `CUSTODY_MODE`) and ModeCollector its value that
// asks for custody in the collector.
const (
	ModeKey       = "ctxflow.custody.mode"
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

// Drop removes the resource spans that declare custody in the collector; it returns the number of
// spans removed.
func Drop(td ptrace.Traces) int {
	dropped := 0
	td.ResourceSpans().RemoveIf(func(rs ptrace.ResourceSpans) bool {
		v, ok := rs.Resource().Attributes().Get(ModeKey)
		if !ok || v.Str() != ModeCollector {
			return false
		}
		for i := 0; i < rs.ScopeSpans().Len(); i++ {
			dropped += rs.ScopeSpans().At(i).Spans().Len()
		}
		return true
	})
	return dropped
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
