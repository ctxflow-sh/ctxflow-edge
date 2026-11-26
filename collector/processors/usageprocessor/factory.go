// Package usageprocessor scores, per trace, how much of the retrieved context the answer used
// (`lexical-overlap-v1`, signal S7) and emits the `ctxflow.usage` span. It is the collector side of
// ADR-013 for third-party instrumentation (OpenInference, OTel GenAI). In the custody config put it
// BEFORE the custody chain, which then removes the text. It never forwards text of its own and
// computes no text hashes; chunk ids leave as stored (`ids: plain`) or keyed (`ids: hmac`).
package usageprocessor

import (
	"context"
	"time"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/processor"
)

// Type is the component type: `usage`.
var Type = component.MustNewType("usage")

// NewFactory returns the factory of the usage processor (traces only).
func NewFactory() processor.Factory {
	return processor.NewFactory(Type, createDefaultConfig,
		processor.WithTraces(createTraces, component.StabilityLevelDevelopment))
}

func createDefaultConfig() component.Config {
	return &Config{
		Enabled:       true,
		IDs:           IDsHMAC,
		Threshold:     DefaultThreshold,
		Settle:        8 * time.Second,
		IdleTimeout:   30 * time.Second,
		TTL:           300 * time.Second,
		MaxTraces:     1000,
		MaxBytes:      64 * 1024 * 1024,
		MaxTraceBytes: 8 * 1024 * 1024,
	}
}

func createTraces(_ context.Context, set processor.Settings, cfg component.Config, next consumer.Traces) (processor.Traces, error) {
	return newUsageProcessor(set, cfg.(*Config), next), nil
}
