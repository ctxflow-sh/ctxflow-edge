package usageprocessor

import (
	"errors"
	"fmt"
	"time"

	"go.opentelemetry.io/collector/config/configopaque"
)

// Config of the usage processor. Zero values are not defaults: use createDefaultConfig.
type Config struct {
	// Enabled turns the processor on. Off, it passes every span through untouched.
	Enabled bool `mapstructure:"enabled"`
	// Threshold is the score at or above which a retrieved item counts as used (0..1).
	Threshold float64 `mapstructure:"threshold"`
	// Settle is how long a trace with a root span must be quiet before it is scored.
	Settle time.Duration `mapstructure:"settle"`
	// IdleTimeout scores a trace without a root (incomplete) after this long without news.
	IdleTimeout time.Duration `mapstructure:"idle_timeout"`
	// TTL is the longest a trace without a root is held; it is then dropped, never scored.
	TTL time.Duration `mapstructure:"ttl"`
	// IDs is how the chunk ids of the usage span leave: IDsHMAC (the default, custody config) as
	// keyed pseudonyms under HMACKey, or IDsPlain (default gateway config, ADR-014) as the store
	// holds them, without a key (as the SDK with CTXFLOW_CUSTODY=off).
	IDs string `mapstructure:"ids"`
	// HMACKey is the customer key (CTXFLOW_HMAC_KEY), used with IDsHMAC. The chunk ids of the usage
	// span are keyed pseudonyms under it; without a key no usage span is emitted (as in the SDK).
	HMACKey configopaque.String `mapstructure:"hmac_key"`
	// MaxTraces, MaxBytes and MaxTraceBytes bound the buffer (traces, total and per trace).
	MaxTraces     int `mapstructure:"max_traces"`
	MaxBytes      int `mapstructure:"max_bytes"`
	MaxTraceBytes int `mapstructure:"max_trace_bytes"`
}

// Values of Config.IDs.
const (
	IDsHMAC  = "hmac"
	IDsPlain = "plain"
)

// Validate checks the id mode and the limits.
func (c *Config) Validate() error {
	var errs []error
	if c.IDs != IDsHMAC && c.IDs != IDsPlain {
		errs = append(errs, fmt.Errorf("ids must be %q or %q, got %q", IDsHMAC, IDsPlain, c.IDs))
	}
	if c.Threshold <= 0 || c.Threshold > 1 {
		errs = append(errs, fmt.Errorf("threshold must be above 0 and at most 1, got %v", c.Threshold))
	}
	if c.Settle < 0 {
		errs = append(errs, errors.New("settle must not be negative"))
	}
	if c.IdleTimeout < c.Settle {
		errs = append(errs, errors.New("idle_timeout must be at least settle"))
	}
	if c.TTL < c.IdleTimeout {
		errs = append(errs, errors.New("ttl must be at least idle_timeout"))
	}
	if c.MaxTraces < 1 || c.MaxBytes < 1 || c.MaxTraceBytes < 1 {
		errs = append(errs, errors.New("max_traces, max_bytes and max_trace_bytes must be positive"))
	}
	if c.MaxTraceBytes > c.MaxBytes {
		errs = append(errs, errors.New("max_trace_bytes must not exceed max_bytes"))
	}
	return errors.Join(errs...)
}
