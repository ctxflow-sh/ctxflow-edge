# ctxflow/otel-prism

ctxflow for Laravel/Prism: GenAI spans for the calls of [Laravel Prism](https://github.com/prism-php/prism) (`prism-php/prism` 0.103.x and 0.104.x), exported to ctxflow by [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel), which it requires. Needs PHP 8.2+ and Laravel 12 or 13 (`illuminate/support`).

```sh
composer require ctxflow/otel-prism
```

Call `Ctxflow\Otel\Ctxflow::init()` once. Laravel's package discovery registers `CtxflowPrismServiceProvider`, which decorates the container's `PrismManager`; every `Prism::text()` and `Prism::structured()` call, with any Prism provider, then gets a `chat <model>` span (CLIENT) per LLM call: provider, request and response model, response id, token usage (cache reads and writes included in `gen_ai.usage.input_tokens`, and given apart), input and output messages, finish reason, and on a failure `error.type` and the error status. A tool loop (several steps in one Prism call) leaves one sibling span per step under the current span, and every tool run an `execute_tool <name>` span (INTERNAL; tool name, description, arguments, result, the id of the matching tool call of the model, `error.type` and the error status when the tool throws or returns an error to the model). The instrumentation wraps the tools of the request while the call runs, so a tool span has its real start and end and is current while the tool runs. The tool spans are siblings of the step spans, as the `chat` spans are made after the call. Prism gives no time per step: a step ends where its first tool started and the next one starts where its last tool ended; when that is not known the wall time of the call is split equally between the steps. A tool declared `concurrent()` runs in another process and gets no span. The structured answer of Anthropic's tool strategy is given once, as text, not also as a call of its internal `output_structured_data` tool. Wrap an agent turn in `Ctxflow\Otel\agentTurn()`. Without discovery, call `PrismInstrumentation::install($app)` from your own service provider.

Streamed calls are not traced, so the `include_usage` option of streamed chats does not apply here (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)). Text: the messages and the tool arguments and results are on the spans as the app wrote them, with no switch to leave them out. Hook choice, limits (streams, embeddings, images and audio are not traced; concurrent tools get no span; `instanceof` on a provider sees the decorator) and the details: [Laravel Prism](https://docs.ctxflow.sh/instrument/php/#laravel-prism). Example: `examples/php/prism/`. Apache-2.0.

## Development

```sh
composer install
vendor/bin/phpstan analyse && vendor/bin/php-cs-fixer fix --dry-run --diff
```

Tier 2 is the `prism-openai-chat` scenario, played by the PHP driver of the repository (`uv run python conformance/harness.py compare php`).
