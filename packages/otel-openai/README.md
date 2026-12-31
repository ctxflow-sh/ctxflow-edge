# ctxflow/otel-openai

ctxflow for OpenAI PHP: GenAI spans for the calls of [`openai-php/client`](https://github.com/openai-php/client) (0.19.2 or later). Spans are exported to ctxflow by [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel), which it requires. Needs PHP 8.2+.

```sh
composer require ctxflow/otel-openai
```

Call `Ctxflow\Otel\Ctxflow::init()` once (or use the zero-code start of [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel)), then build the client through ctxflow:

```php
use Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation;

$client = OpenAiInstrumentation::factory()->withApiKey($key)->make();
```

`OpenAiInstrumentation::factory()` returns an `OpenAI\Factory` that sends through a PSR-18 decorator, which gives each chat completion, Responses API and embeddings call a GenAI span (provider, model, token usage, input and output text of a chat, error status and type; the texts and the vectors of an embeddings call are not copied; a response that is not 2xx is an error). `gen_ai.provider.name` is `openai`, or `azure.ai.openai` when the base URI is an Azure OpenAI host (`*.openai.azure.com`, `*.cognitiveservices.azure.com`). A refusal of the model is an output text part. Why the HTTP layer: the library has no event or middleware API, a PSR-18 client is its public extension point (`withHttpClient()`), and this needs no PHP extension and no patching. The bodies of the HTTP calls are the contract, so it does not depend on the classes of a library version. Streamed calls (`createStreamed()`) have the same span: the response body is wrapped and its server-sent events are read as the app reads them (nothing is buffered, the app gets every byte as it comes), and the span ends when the stream is read to its end, closed, or fails. The output text comes from the deltas. Token usage is set only when the stream carries it (chat completions with `stream_options.include_usage`, the `response.completed` event of the Responses API); it is never estimated, and the instrumentation never adds `stream_options` to your request (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)). The span ends at the end of the stream as the stream says it (`[DONE]` for chat completions, `response.completed`, `response.incomplete`, `response.failed` or an `error` event for the Responses API), because an app often stops reading there and keeps the stream object alive; a body read to its end, closed or failing ends it too. A stream that is closed early has the text read so far and no finish reason. A streamed call that the API refuses with a 4xx or 5xx status throws in Guzzle (its stream handler keeps `http_errors` on): the span has `error.type` set to the exception class, not the provider error code that a non-streamed call gets. `factory()` and `instrument($factory)` set the stream handler that the library would choose for the inner client (Guzzle, Symfony `Psr18Client`) and send it through the traced client; if you only pass `httpClient()` to `withHttpClient()`, add your own `withStreamHandler()`. `php-http/discovery` is a direct dependency (it finds the PSR-18 client). See [OpenAI PHP](https://docs.ctxflow.sh/instrument/php/#openai-php) and `examples/php/openai/`.

Text: the messages, the tool arguments and the tool results are on the spans as the app wrote them, with no switch to leave them out. The tested versions are listed in the [repository README](https://github.com/ctxflow-sh/ctxflow-edge#supported-frameworks). Apache-2.0.

## Development

```sh
composer install
vendor/bin/phpstan analyse && vendor/bin/php-cs-fixer fix --dry-run --diff
```

Tier 2 is the `openai-php-chat` scenario, played by the PHP driver of the repository (`uv run python conformance/harness.py compare php`).
