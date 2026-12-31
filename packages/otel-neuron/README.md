# ctxflow/otel-neuron

ctxflow for Neuron AI: spans for the agent runs, model calls and tool calls of [Neuron AI](https://github.com/neuron-core/neuron-ai) (`neuron-core/neuron-ai` 4.x, MIT). Spans are exported to ctxflow by [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel), which it requires. Needs PHP 8.2+.

```sh
composer require ctxflow/otel-neuron
```

Call `Ctxflow\Otel\Ctxflow::init()` once (or use the zero-code start of [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel)), then instrument each agent once:

```php
use Ctxflow\Otel\Instrumentation\Neuron\NeuronInstrumentation;

NeuronInstrumentation::instrument($agent);
```

`NeuronInstrumentation::instrument($agent)` subscribes a listener to the agent and makes an `invoke_agent` span for each run, a `chat` span for each model call and an `execute_tool` span for each tool call. Why events: Neuron emits typed observability events (PSR-14, one dispatcher for each agent) and `Agent::subscribe()` is its public API, so this needs no patching and no PHP extension, and it covers every provider of Neuron (the model call is read from Neuron's own `Message` and `Usage`, not from HTTP bodies). The run makes its own `invoke_agent` span, so `agentTurn()` is not needed; inside `agentTurn()` no second one is made. The package requires `neuron-core/neuron-ai` `^4.0`. Every 4.x release is MIT-licensed (checked up to 4.1.39); the suite runs against 4.1.x. Limits: (1) a failing tool in a parallel batch (`parallelToolCalls()`) ends its span with ERROR and `error.type` set to the class of the exception, the other tools of the batch end without a status, and the agent span ends with ERROR. Neuron reports the failure only in the message of the exception ("Tool NAME failed with CLASS: ..."), and the instrumentation reads the tool name from it; if the batch has several calls of the same tool, which one failed is not known, so none of them is marked (the agent span still ends with ERROR). (2) The `Summarization` middleware calls the provider directly and Neuron emits no event for that call and keeps neither its usage nor its response (only the summary text goes to the history), so its model call and tokens are not traced: Neuron has no public hook for them. The only public point is the HTTP client of the provider, which this instrumentation does not use by design. See [Neuron AI](https://docs.ctxflow.sh/instrument/php/#neuron-ai) and `examples/php/neuron/`.

Text: the messages, the tool arguments and the tool results are on the spans as the app wrote them, with no switch to leave them out. Neuron's OpenAI and Mistral providers add `stream_options.include_usage` to their streamed requests themselves. The tested versions are listed in the [repository README](https://github.com/ctxflow-sh/ctxflow-edge#supported-frameworks). Apache-2.0.

## Development

```sh
composer install
vendor/bin/phpstan analyse && vendor/bin/php-cs-fixer fix --dry-run --diff
```

Tier 2 is the `neuron-php-agent` scenario, played by the PHP driver of the repository (`uv run python conformance/harness.py compare php`).
