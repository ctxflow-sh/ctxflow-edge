# ctxflow/otel-llphant

ctxflow for LLPhant: GenAI spans for the chats, embeddings and tool calls of [LLPhant](https://github.com/LLPhant/LLPhant) (`theodo-group/llphant` 1.10.11 or later). Spans are exported to ctxflow by [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel), which it requires. Needs PHP 8.2+.

```sh
composer require ctxflow/otel-llphant
```

Call `Ctxflow\Otel\Ctxflow::init()` once (or use the zero-code start of [`ctxflow/otel`](https://packagist.org/packages/ctxflow/otel)), then give each LLPhant class its traced client:

```php
use Ctxflow\Otel\Instrumentation\LLPhant\LlphantInstrumentation;
use LLPhant\Chat\OpenAIChat;

$chat = new OpenAIChat(LlphantInstrumentation::openAiConfig(model: 'gpt-4o-mini'));
```

Each LLPhant class sends its LLM calls through a client that the app can inject, so `LlphantInstrumentation` has one builder per class, and each chat or embeddings request is a GenAI span (`chat` or `embeddings`, with the provider, the model, the token usage the provider reports, the messages of a chat, and the error type and status of a failure; the vectors of an embedding are never copied). `openAiConfig()` (`OpenAIChat`, the OpenAI embedding generators; `gen_ai.provider.name` `openai`), `mistralConfig()` (`MistralAIChat`, `MistralEmbeddingGenerator`; `mistral_ai`), `geminiConfig()` (`GeminiAIChat`, which uses the OpenAI-compatible endpoint of Gemini; `gcp.gemini`) and `anthropicConfig()` (`AnthropicChat`; `anthropic`) return the config for the class; `ollamaChat($config)` and `ollamaEmbeddingGenerator($config)` return the Ollama object (`ollama`; `OllamaChat` has no client option, so the builder replaces its public Guzzle client by one with the same options). `LlphantInstrumentation::tool($functionInfo)` wraps a tool so that each call the model makes gets an `execute_tool <name>` span, for every chat. Not traced: streamed chats, `embedDocuments()` of the OpenAI and Mistral generators (LLPhant sends it through a client it finds by itself; `embedText()` is traced), and the LM Studio and Voyage AI classes. LLPhant has no agent concept: use `agentTurn()`. A call whose answer is not 2xx (a 3xx that is not followed too) ends the span with ERROR and the error code of the provider, else the HTTP status, as `error.type`; LLPhant's own exception is rethrown as it is. The spans of the OpenAI path keep the scope `ctxflow.instrumentation.openai-php`; those of the other providers, and the tool spans, have `ctxflow.instrumentation.llphant`. LLPhant 1.10 requires `openai-php/client` 0.19.x. See [LLPhant](https://docs.ctxflow.sh/instrument/php/#llphant) and `examples/php/llphant/`.

Text: the messages, the tool arguments and the tool results are on the spans as the app wrote them, with no switch to leave them out. Streamed chats are not traced. The tested versions are listed in the [repository README](https://github.com/ctxflow-sh/ctxflow-edge#supported-frameworks). Apache-2.0.

## Development

```sh
composer install    # needs ext-gd, ext-dom, ext-zip and ext-xml (LLPhant pulls phpoffice/phpword)
vendor/bin/phpstan analyse && vendor/bin/php-cs-fixer fix --dry-run --diff
```

Tier 2 is the `llphant-chat` and `llphant-providers` scenarios, played by the PHP driver of the repository (`uv run python conformance/harness.py compare php`).
