# ctxflow/otel-laravel-ai

ctxflow for the Laravel AI SDK: GenAI spans for the agents of [`laravel/ai`](https://github.com/laravel/ai) (1.7 or a later 1.x), exported to ctxflow by [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel), which it requires. Needs PHP 8.3+ and Laravel 12 or 13.

```sh
composer require ctxflow/otel-laravel-ai
```

Call `Ctxflow\Otel\Ctxflow::init()` once, in the `register()` method of a service provider. Laravel's package discovery registers `CtxflowLaravelAiServiceProvider`, which listens to the events of laravel/ai, streamed runs included:

- `invoke_agent <agent>` for each agent run (no `agentTurn()` needed): the `name()` of the agent, else its class short name; prompt and final text, provider and requested model, and, for a remembered conversation, its id and the key of its participant. It is current while the run goes on, so what a tool traces nests under it. A run directly inside `agentTurn()` adds no span of its own, and neither do the runs that follow it there: the span of the helper is their turn, and keeps only what the helper set. Only a run nested in another run gets its own span.
- `chat <model>` (CLIENT) for each model call of the tool loop: instructions, input and output messages, finish reason, response model, token usage (cached input included in `gen_ai.usage.input_tokens`; cache and reasoning tokens given apart), and on a failure the provider's error code and message.
- `execute_tool <name>` for each tool run: description, arguments, result and the id of the model's tool call. A tool that throws gets the error; laravel/ai goes on with the run.
- `embeddings <model>` (CLIENT): provider, model and input tokens, no texts and no vectors.

An app that turned package discovery off calls `LaravelAiInstrumentation::install($app)` from the `boot()` of its own provider.

Limits:

- A stream that the app does not read to its end has no end event, so its spans are closed, without output, when the request ends (`app()->terminating()`, under Octane too) or when a queue worker ends its job (processed, failed or thrown; not for the `sync` queue, whose caller is still running). Until then the turn of that stream stays the current span.
- A queue job that calls `$this->fail()` while a turn is open closes that turn early.
- On the first turn with `RememberConversation`, laravel/ai runs a `ConversationTitleAgent` model call: it shows as a sub-agent inside the turn, and its tokens count in the turn.
- Reranking, images, audio and transcriptions are not traced.
- Text: prompts, answers and tool arguments and results are on the spans as they are, with no switch to leave them out.

Example: `examples/php/laravel-ai/`. Apache-2.0.

## Development

```sh
composer install
vendor/bin/phpstan analyse && vendor/bin/php-cs-fixer fix --dry-run --diff
```

Tier 2 is the `laravel-ai-agent` scenario, played by the PHP driver of the repository (`uv run python conformance/harness.py compare php`).
