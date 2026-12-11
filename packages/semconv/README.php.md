# ctxflow/semconv

ctxflow semantic conventions (C1-C9) for PHP: one `final class Ctxflow\Semconv\Semconv` with the attribute name constants, the `gated` and `baggage` key lists and `isGatedKey()`. Generated from a single registry; no runtime dependencies.

```php
use Ctxflow\Semconv\Semconv;

$span->setAttribute(Semconv::SOURCE_ID, 'policies/vacation.md');
```

You do not need to require it yourself: the SDK [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel) depends on it.

Documentation and the attribute reference: https://docs.ctxflow.sh. Release notes: `CHANGELOG.md`. Apache-2.0.
