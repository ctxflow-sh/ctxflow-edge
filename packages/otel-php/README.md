# ctxflow/otel

ctxflow for PHP: a thin OpenTelemetry distribution. It reads the `CTXFLOW_*` variables, declares itself in the resource (`telemetry.distro.name=ctxflow/otel`), puts the conversation, the user and the pipeline on every span, and exports the spans to ctxflow by OTLP/HTTP (protobuf). It does not hash, score or hide data. The behaviour is the SDK specification, `docs/sdk-spec.md` of the ctxflow-edge repository.

Needs PHP 8.2+ and `ext-mbstring`. It needs `open-telemetry/sdk` and `exporter-otlp` 1.3 or later (older versions miss APIs it uses or drop attributes); `make test-php-lowest` checks the floors. HTTP goes through Guzzle 7.15.2+ or 8.0.1+ (any PSR-18 client that `php-http/discovery` finds works). `ext-protobuf` is optional and makes the encoding faster.

## Install

```sh
composer require ctxflow/otel
```

In the monorepo, `ctxflow/semconv` (the generated `Ctxflow\Semconv\Semconv` constants, `packages/semconv/generated/php/Semconv.php`) comes from a Composer path repository (`../semconv`, see `composer.json`). On Packagist each package comes from its read-only mirror (`tools/php_split.py`, job `packagist` of `release.yml`), without the `repositories` entry.

## Use

Point the exporter at the collector or the core with the standard variables (`OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_SERVICE_NAME`), then choose one:

**Zero code.** Set `OTEL_PHP_AUTOLOAD_ENABLED=true` in the environment of the PHP process (with php-fpm, `env[...]` in the pool, or `clear_env = no`). The SDK installs itself when Composer's autoloader loads.

**One line.**

```php
use Ctxflow\Otel\Ctxflow;
use function Ctxflow\Otel\conversation;

Ctxflow::init();
$tracer = \OpenTelemetry\API\Globals::tracerProvider()->getTracer('my-app');

conversation(function () use ($tracer) {
    $span = $tracer->spanBuilder('chat')->startSpan();
    // ... call the model ...
    $span->end();
}, 'conv-1', endUserId: 'u1');
```

`conversation($block, $conversationId, $endUserId, $title, $propagate, $turn)` runs the block and marks the active span (if any) and every span started inside with the conversation (it opens no span), and restores the context on exit. The first mark wins: a span that already belongs to another conversation keeps its id. A block that marks no span logs one warning per process. With `turn: 'support-bot'` it also opens the turn, the same `invoke_agent` span as `agentTurn()` (the block receives the turn). By default the marks are in the process-local context only: this process's spans carry them and they reach the backend with the spans. With `propagate: true` the id and the end user also go in the baggage, so they travel to the services you call. The baggage travels in plain HTTP headers to every service the process calls, third parties too; the backend resolves the marks per trace from the spans, so downstream spans do not need them. A block with the id of the enclosing conversation (this process's mark, else the incoming baggage) reopens it: it keeps the outer title and end user unless it passes its own. A block with another id inherits nothing, so no user is attributed to another conversation. The conversation keys of the baggage around the block never leak inside. An exception in the block is recorded on the active span, if any (no span is opened), with `ctxflow.conversation.id` on the `exception` event, and rethrown. `Conversation::start(...)` returns the scope to `detach()` yourself. A turn (`agentTurn()`) opens a span: without an active span it starts a trace, so two turns are two traces with the same conversation id; inside an active span (for example an HTTP request) it is that span's child. Values must be non-empty and trimmed. A bad value throws `InvalidArgumentException`.

Prompts: `prompt()` runs a block with the live version of a prompt that you manage in ctxflow. Your ctxflow server has to support prompt download.

```php
use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Prompt;
use OpenTelemetry\API\Globals;
use function Ctxflow\Otel\conversation;
use function Ctxflow\Otel\prompt;

Ctxflow::init();
$tracer = Globals::tracerProvider()->getTracer('my-app');

conversation(function () use ($tracer) {
    prompt(function (Prompt $p) use ($tracer) {
        $span = $tracer->spanBuilder('chat')->setAttribute('gen_ai.operation.name', 'chat')->startSpan();
        $system = $p->render(product: 'Acme'); // call your model here
        $span->end();
    }, 'support-answer', fallback: 'You answer questions about {{product}}.');
}, 'conv-42');
```

`$p->text` is the text, `$p->render(...)` fills its `{{name}}` variables (values are strings; named arguments, or a spread array), and `$p->version` is `null` with the fallback. The spans that start inside the block carry `ctxflow.prompt.name` and `ctxflow.prompt.version`. ctxflow shows the prompt of a turn from its model-call spans: an instrumentor makes them; a span that you make by hand needs `gen_ai.operation.name` (`chat`, `text_completion` or `generate_content`), as above. A prompt can have several live versions, each with a share of the conversations. One conversation keeps one version; without a conversation, pass the same `key:` to keep it. `prompt()` returns what the block returns. `Prompt::start(...)` and `end()` do the same without a closure (use them inside a generator).

The download uses `CTXFLOW_CORE_ENDPOINT` and `CTXFLOW_API_KEY` when both are set (set them if you export through a collector), else your OTLP traces endpoint and its `Authorization` header. With no copy and a failed download, the block takes `fallback`, or throws `RuntimeException` without one. Full rules: [SDK specification, section 4.11](https://github.com/ctxflow-sh/ctxflow-edge/blob/main/docs/sdk-spec.md#411-prompts-prompt).

The copy is fresh for 60 seconds. Give a PSR-16 cache (`psr/simple-cache` 1.x to 3.x, which your framework brings; the package does not require it) so that the copy lasts between requests and processes; **without one, PHP-FPM downloads in every request**. Set it once, or pass `cache:` to a call:

```php
// Laravel, in a service provider
use Ctxflow\Otel\Ctxflow;
use Illuminate\Support\Facades\Cache;

public function boot(): void
{
    Ctxflow::setPromptCache(Cache::store());
}
```

```php
// Symfony, in src/Kernel.php
use Ctxflow\Otel\Ctxflow;
use Symfony\Component\Cache\Psr16Cache;

public function boot(): void
{
    parent::boot();
    Ctxflow::setPromptCache(new Psr16Cache($this->container->get('cache.app')));
}
```

The first use of a prompt with no copy waits 2 seconds at most (the name lookup of the system is not bounded). In PHP-FPM an old copy is refreshed at the end of the request; anywhere else (CLI, queue workers, Octane, FrankenPHP, RoadRunner, Swoole) the block that finds it downloads in line, within 1 second, at most once a minute. The PHP-FPM refresh comes after the response and closes the session: in the request that refreshes, output of object destructors is lost, and so are their writes to `$_SESSION`.

Data processing: a pipeline groups the steps of one run of a job; a step is one named unit of work with artifacts in and out, which link it to the conversations that read its output.

```php
use Ctxflow\Otel\Hash;
use function Ctxflow\Otel\artifact;
use function Ctxflow\Otel\pipeline;
use function Ctxflow\Otel\step;

pipeline(function () {
    $doc = artifact('document', 'crm/42', 'v7');
    step(function ($run) use ($doc) {
        $run->output(artifact('chunk', Hash::chunkId('crm/42', 'v7', 'splitter-1', 0)), [$doc]);
    }, 'split', inputs: [$doc]);
}, 'sync-2026-12-03', 'crm-sync');
```

`pipeline($block, $pipelineId, $name, $parent, $step, $inputs, $attempt, $propagate)` marks the active span (if any) and every span started inside with `ctxflow.pipeline.id` (and the name and the parent) and opens no span (`Pipeline::span()` is `null`). The first mark wins, and a block that marks no span logs one warning per process. `step($block, $name, $inputs, $attempt, $propagate)` opens the step span of the pipeline around it: `step <name>`, with the inputs when it starts and the outputs when it ends, and it marks an error; `pipeline(..., step: $name)` opens the same span. Outside a pipeline, `step()` opens the span with no pipeline keys and logs one warning. It does not inherit `$propagate` from the pipeline: pass it to put the keys in the baggage. In `pipeline()`, the same id as the block around it reopens that pipeline. Without an active span a step starts a trace, so the steps of a pipeline are separate traces that share the pipeline id. `$inputs` and `$attempt` need `$step`. Its keys are process-local by default; `propagate: true` also puts them in the baggage (same warning). Without `$step`, `end($error)` and the `pipeline()` helper record the error on the active span, if any: it has the run mark, the ERROR status and the `exception` event, so a job that fails before its first step shows as a failed run with no steps. `dataWriteSpan` inside a `pipeline` block adds its id, name and parent. See [section 4.8 of the SDK specification](https://github.com/ctxflow-sh/ctxflow-edge/blob/v0.8.1/docs/sdk-spec.md).

Optional title: `conversation($block, 'conv-42', title: 'Alta de empleado')` also sets `ctxflow.conversation.title` on every span inside (trimmed; empty after trimming throws `InvalidArgumentException`). The title is not baggage, with or without `propagate`: it stays in the process and is not sent to other services. A nested block with the same id inherits it (and the end user), one with another id starts without either, and an inner `$title` wins.

One request is one process: the spans are batched and sent when the process ends (shutdown function), also in php-fpm. A long-lived worker has no timer: without `forceFlush()` its spans wait until a span ends more than 5 s after the first one that is waiting, until 512 are waiting or until the process ends, so call `$provider->forceFlush()` (the provider that `Ctxflow::init()` returns) after each job. Export errors are logged by the SDK and never thrown.

## Record reads

A tool that returns records declares which ones, by id and version and never by content:

```php
use function Ctxflow\Otel\declareDataRead;

// inside the tool span
declareDataRead('sql', 'client.customers', [$row['id']], [$row['updated_at']->format(DATE_ATOM)]);
```

`DataRead::attributes($kind, $source, $ids, $versions, $status, $rowCount, $truncated, $title)` (also `dataRead(...)`) is the pure function that returns the `ctxflow.data.*` attributes; `DataRead::declare(...)` (also `declareDataRead(...)`) writes them on the current span, which must be the tool's own span and not a child client span such as a database call. Called with no active span, or when the current span is not recording (it ended or was sampled out), it writes nothing and logs one warning in the OpenTelemetry SDK log (once per process): call it inside the tool's execution, before the span ends. `$kind` is `'sql'` or `'api'`; `$source` is a table or an endpoint template (`GET /customers/{id}`); `$versions` has the same order as `$ids`. An aggregate has no primary key: pass `[]`. Invalid values are left out, never thrown (SDK specification, section 4.5).

Ids leave as you declare them. If a key is personal data (an email, a national id), pass a surrogate id instead.

## Record writes

An app or an ETL that writes records declares which ones, by id and new version and never by content. One `data.write` span carries the whole list:

```php
use function Ctxflow\Otel\dataWriteSpan;

$rows = $db->upsertCustomers($batch);
dataWriteSpan(
    static fn() => null, // the span marks the write; start it after the write, with the new versions
    'client.customers',
    array_column($rows, 'id'),
    array_map(static fn(array $r): string => $r['updated_at']->format(DATE_ATOM), $rows),
);
```

`DataWrite::attributes($source, $ids, $versions)` (also `dataWrite(...)`) is the pure function that returns the `ctxflow.data.*` attributes; `DataWrite::span($block, $source, $ids, $versions)` (also `dataWriteSpan(...)`) runs `$block` inside a `data.write` span with them. `$versions` has the same order as `$ids`. Invalid values are left out, never thrown (SDK specification, section 4.6).

Ids leave as you declare them. If a key is personal data (an email, a national id), pass a surrogate id instead. Only source, ids and versions leave, never the content of a record.

## Declared operation

A tool or a call can state what it does to the client system with one of `read`, `write`, `update` or `delete`. On a tool, inside the tool:

```php
use function Ctxflow\Otel\declareDataOperation;

declareDataOperation('update'); // the span of the tool
```

To state the operation of one specific call (for example a `POST /graphql` that only reads), the attribute must be on that call's own span. If you start the span yourself, set `DataOperation::attributes('read')` on it:

```php
$span->setAttributes(\Ctxflow\Otel\DataOperation::attributes('read'));
```

`DataOperation::attributes($operation)` (also `dataOperation(...)`) is the pure function that returns `['ctxflow.data.operation' => $operation]`; `DataOperation::declare($operation)` (also `declareDataOperation(...)`) writes it on the current span. A value that is not one of the four gives no attributes, never an error (SDK specification, section 4.7). The declaration belongs to the span that carries it: a tool states what the tool does and its child spans do not inherit it, and the receiver shows it next to what the calls of the tool do. To state the operation of one specific call, put it on that call's own span.

## When the source changed

Say when the document you read changed in its source system, and its `ingest.parse` span carries `ctxflow.source_modified_at`. Give a `DateTimeInterface` or an RFC 3339 string with offset (`Z` included). `null` means unknown. A leap second (`:60`), a year outside 0001-9999, a date without offset or any other value sends nothing and logs one warning; your code goes on. The value is never part of a chunk id, a source version or a hash.

`sourceModifiedAt($value, $fn)` applies to every span named `ingest.parse` that starts inside `$fn`, and returns what `$fn` returns, so wrap the read of ONE document. A span that already has the key keeps its value.

```php
use OpenTelemetry\API\Globals;

use function Ctxflow\Otel\sourceModifiedAt;

$tracer = Globals::tracerProvider()->getTracer('loader');
$text = sourceModifiedAt($file->updatedAt, function () use ($tracer, $file): string { // from your source system
    $span = $tracer->spanBuilder('ingest.parse')->startSpan();
    try {
        return parse($file);
    } finally {
        $span->end();
    }
});
```

Without the block, give the attribute to the span: `$tracer->spanBuilder('ingest.parse')->setAttributes(Ctxflow\Otel\sourceModifiedAtAttributes($value))`.

## Selection steps

Any step that receives retrieved items and passes on only some of them (a reranker, a decision model, a filter, a cut to a token budget) is wrapped once. As in the other helpers, the block comes first:

```php
use Ctxflow\Otel\SelectionStep;
use function Ctxflow\Otel\selection;
use function Ctxflow\Otel\selectionSpan;

$chunks = [
    (object) ['id' => 'a', 'text' => 'Refunds take 5 days.'],
    (object) ['id' => 'b', 'text' => 'Orders ship on Monday.'],
];
$cut = fn(array $items): array => array_slice($items, 0, 1);

$decide = selection(
    fn(array $items, string $word): array => array_filter($items, fn($chunk) => str_contains($chunk->text, $word)),
    'decision_model',
);
// For items whose id has another name, pass `key: fn($chunk) => $chunk->ref`.
$fit = selection($cut, 'fit_prompt', reason: 'token budget');
$fit($decide($chunks, 'Refunds'));

$kept = selectionSpan(function (SelectionStep $step) use ($chunks, $cut) {
    $kept = $cut($chunks);
    $step->keep($kept);

    return $kept;
}, 'trim', $chunks, reason: 'token budget');
```

`selection($block, $name, $reason, $source, $key)` (also `Selection::wrap(...)`) returns a closure that takes the arguments of `$block` (by value: a block with by-reference parameters needs `selectionSpan`) and returns what it returns. In a `strict_types` file a wrapped call converts scalars as a non-strict call does (`"2"` for an `int` parameter is accepted); the same holds for `key`. What the step received is its first argument, what it kept is what it returns. `selectionSpan($block, $name, $items, $reason, $source, $key)` (also `Selection::span(...)`) is for a step that is not one call: `$step->keep(...)` takes items or ids and adds up.

Each run is a `retrieval.select` span with `ctxflow.tool.kind` `select`, `ctxflow.selection.name`, the received items in `ctxflow.selection.input_*` and the kept ones in `ctxflow.retrieval.item_*`, with the marks of the conversation and pipeline around it.

- An item is an array, an `ArrayAccess` object or another object with `node_id`, `nodeId`, `id_` or `id`, or a string or int that is the id. `key` gives the id instead. A kept id that matches a received item carries that item's hash, score and metadata; when two received items share an id, it takes the last one.
- A bare value passed on that matches no received id or value depends on what the step received. If the step received items and none of them was a bare string or number (`null` and booleans do not count), a string is never an id: when its text hash matches a received item it is that item, with its id, score and metadata (the last one if several match), else it is sent with an empty id and only its hash; a number is an id. When the step received strings or numbers, or nothing, the value is an item like them, so it goes through `key`.
- A list of items has no list in it. A received, returned or kept value with an entry that is a list itself (an empty array or one with keys 0, 1, ...; an array with other keys is an item) sends no ids, with one warning: for a step that returns more than its items, use `Selection::span` (`selectionSpan`) and `keep()`.
- An entry `[document, score]` is an item: a list of exactly two, a number second and not a list first. Id, text and metadata come from the document, the score from the second member; `key` receives the entry as it is. It is the one list allowed among the entries. A pair that is passed on is read like its first member (the same matching, the same privacy rules), with the score of the pair. A whole value of exactly an object and a number is one pair, not a list of items: it sends no ids.
- A `null` or boolean entry has an empty id and hash, also with `key`.
- When the step received a value that is not a list of items (an iterator, a list of lists), a string passed on may be a text: without `key` it is sent with an empty id and only its hash.
- With `key`, a bare string is the text of the item: `key` gives only the id, and the hash of the string is always sent. A number has no text.
- A `{node, score}` wrapper is an item too (the LlamaIndex `NodeWithScore`): when `node` is an object or an array that is not a list, id, text and metadata always come from it, also if the wrapper has an id of its own; the score, if any, comes from the wrapper. `key` receives the wrapper.
- A whole number is the id as its digits (`2` and `2.0` give `"2"`); any other number with a fraction is not an id. A float above 2^53−1 gives no id either, as it has lost digits: pass a string or an int. Of the text fields, the first that is not empty or blank is hashed. A numeric source key is sent as a string.
- Text never leaves as an id: without `key`, a bare string with a line break (LF, CR, VT, FF, FS, GS, RS, NEL, U+2028, U+2029) or more than 256 characters is taken as text. Its id is empty, only its hash is sent, and one warning per process says to pass `key`. An id returned by `key` or read from an id field is sent as it is.
- The score is `score`; the scores of a list are sent only when every item has one.
- Text (`text`, `content`, `pageContent`, `page_content`) is only hashed, never sent. From `metadata`, only the source keys leave: `ctxflow.source_id`, `ctxflow.source_version`, `ctxflow.source_hash`, `ctxflow.chunker_version`, `ctxflow.embed_model`.
- `source: 'crm'` says that the items are records of that data source (`ctxflow.data.source`). `reason` is a short label, never content.
- A list is an array with integer keys (as after `array_filter()`), not a `Collection`: pass `->all()`. `keep([])`, or returning `[]`, sends an empty list: nothing was kept. Without `keep()`, or when the result is not a list, no item ids are sent and one warning says so.
- An exception of your code propagates unchanged and marks the span, with no item ids. An item that cannot be read never breaks the step: it keeps its place with an empty id and hash (not verifiable), and one warning says so.

## Hashes

The SDK hashes nothing by itself. These helpers give you the same hashes as the Python SDK and the core, to set on your own spans. Plain sha256 (hex), no key.

```php
use function Ctxflow\Otel\chunkTextHashes;
use function Ctxflow\Otel\sourceHash;
use function Ctxflow\Otel\textHash;

sourceHash($fileBytes); // value of ctxflow.source_hash
chunkTextHashes(array_map(fn ($c) => $c->text, $chunks)); // text hashes for ingest.upsert, same order as the chunk ids
textHash($item->text); // compare with the retrieval item_hashes
```

Each helper is also a static method of `Ctxflow\Otel\Hash`.

- `sourceHash($data)`: sha256 of the bytes of the original document, with no normalization. Use it for `ctxflow.source_hash`.
- `textHash($text)` (also `contentHash($text)`): sha256 of `normalizeText($text)`, or `null` if no text is left. `normalizeText` is Unicode NFC, each run of Unicode white space as one space, trimmed; case is kept. Use it to match the `item_hashes` of retrieval spans with the hashes you wrote on ingestion.
- `chunkTextHashes($texts)`: `textHash` of each chunk text of a write, `''` where there is none. Set it as the text hashes of `ingest.upsert`.
- `asId($value)`: a chunk id as the store holds it: a string as it is (no trimming), an integer as its decimal digits, anything else `''`.

NFC uses `ext-intl` when it is loaded, else the `symfony/polyfill-intl-normalizer` that the package requires (slower). White space is Unicode `White_Space` (not `trim()` or `\s`), so the hashes match the other SDKs. Invalid UTF-8 is replaced by U+FFFD before hashing.

## Library instrumentation

`agentTurn(callable $block, string $agent)` (next to `conversation()`) runs a block as one agent turn: an `invoke_agent <agent>` span that the LLM spans nest under; an exception is recorded and rethrown unchanged. The block receives the turn: `$turn->setInput($question)` and `$turn->setOutput($answer)` set `input.value` and `output.value` as plain text (a block without parameter works too).

`tool(callable $block, string $name, ?string $callId = null)` runs a block as one tool call, for a tool that no instrumentation traces: an `execute_tool <name>` span with `ctxflow.tool.kind` `tool`, `ctxflow.tool.name` and, if you pass it, `ctxflow.tool.call_id` (the id the model gave to the call). The status stays unset when the block returns (ctxflow shows a finished span with no error as ok); an exception is recorded (`error.type`, ERROR status) and rethrown unchanged. `$name` and `$callId` are non-empty and trimmed, else `InvalidArgumentException`: `tool(fn () => lookup($args), 'lookup_policy', callId: $call->id)`.

Optional, and only active when the library is installed (`openai-php/client`, `theodo-group/llphant` and `neuron-core/neuron-ai` are in `suggest` and `require-dev`, never in `require`). The tested versions are listed in the [repository README](https://github.com/ctxflow-sh/ctxflow-edge#supported-frameworks).

Text: these instrumentations put the messages, the tool arguments and the tool results on the spans as the app wrote them, and have no switch to leave them out. Streaming tokens: a streamed chat completion reports token usage only when the request sets `stream_options` with `include_usage`, and the instrumentations never add it ([Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)). LLPhant and Prism do not trace streamed chats, so it does not apply to them; Neuron's OpenAI and Mistral providers add it to their streamed requests themselves.

**`openai-php/client`** (0.19.2 or later): `Ctxflow\Otel\Instrumentation\OpenAI\OpenAiInstrumentation::factory()` returns an `OpenAI\Factory` that sends through a PSR-18 decorator, which gives each chat completion, Responses API and embeddings call a GenAI span (provider, model, token usage, input and output text of a chat, error status and type; the texts and the vectors of an embeddings call are not copied; a response that is not 2xx is an error). `gen_ai.provider.name` is `openai`, or `azure.ai.openai` when the base URI is an Azure OpenAI host (`*.openai.azure.com`, `*.cognitiveservices.azure.com`). A refusal of the model is an output text part. Why the HTTP layer: the library has no event or middleware API, a PSR-18 client is its public extension point (`withHttpClient()`), and this needs no PHP extension and no patching. The bodies of the HTTP calls are the contract, so it does not depend on the classes of a library version. Streamed calls (`createStreamed()`) have the same span: the response body is wrapped and its server-sent events are read as the app reads them (nothing is buffered, the app gets every byte as it comes), and the span ends when the stream is read to its end, closed, or fails. The output text comes from the deltas. Token usage is set only when the stream carries it (chat completions with `stream_options.include_usage`, the `response.completed` event of the Responses API); it is never estimated, and the instrumentation never adds `stream_options` to your request (see [Token usage of streamed calls](https://github.com/ctxflow-sh/ctxflow-edge#token-usage-of-streamed-calls)). The span ends at the end of the stream as the stream says it (`[DONE]` for chat completions, `response.completed`, `response.incomplete`, `response.failed` or an `error` event for the Responses API), because an app often stops reading there and keeps the stream object alive; a body read to its end, closed or failing ends it too. A stream that is closed early has the text read so far and no finish reason. A streamed call that the API refuses with a 4xx or 5xx status throws in Guzzle (its stream handler keeps `http_errors` on): the span has `error.type` set to the exception class, not the provider error code that a non-streamed call gets. `factory()` and `instrument($factory)` set the stream handler that the library would choose for the inner client (Guzzle, Symfony `Psr18Client`) and send it through the traced client; if you only pass `httpClient()` to `withHttpClient()`, add your own `withStreamHandler()`. `php-http/discovery` is a direct dependency (it finds the PSR-18 client); the package conflicts with `openai-php/client` below 0.19.2. See [OpenAI PHP](https://docs.ctxflow.sh/instrument/php/#openai-php) and `examples/php/openai/`.

**LLPhant** (`theodo-group/llphant` 1.10.11 or later): each LLPhant class sends its LLM calls through a client that the app can inject, so `LlphantInstrumentation` has one builder per class, and each chat or embeddings request is a GenAI span (`chat` or `embeddings`, with the provider, the model, the token usage the provider reports, the messages of a chat, and the error type and status of a failure; the vectors of an embedding are never copied). `openAiConfig()` (`OpenAIChat`, the OpenAI embedding generators; `gen_ai.provider.name` `openai`), `mistralConfig()` (`MistralAIChat`, `MistralEmbeddingGenerator`; `mistral_ai`), `geminiConfig()` (`GeminiAIChat`, which uses the OpenAI-compatible endpoint of Gemini; `gcp.gemini`) and `anthropicConfig()` (`AnthropicChat`; `anthropic`) return the config for the class; `ollamaChat($config)` and `ollamaEmbeddingGenerator($config)` return the Ollama object (`ollama`; `OllamaChat` has no client option, so the builder replaces its public Guzzle client by one with the same options). `LlphantInstrumentation::tool($functionInfo)` wraps a tool so that each call the model makes gets an `execute_tool <name>` span, for every chat. Not traced: streamed chats, `embedDocuments()` of the OpenAI and Mistral generators (LLPhant sends it through a client it finds by itself; `embedText()` is traced), and the LM Studio and Voyage AI classes. LLPhant has no agent concept: use `agentTurn()`. A call whose answer is not 2xx (a 3xx that is not followed too) ends the span with ERROR and the error code of the provider, else the HTTP status, as `error.type`; LLPhant's own exception is rethrown as it is. The spans of the OpenAI path keep the scope `ctxflow.instrumentation.openai-php`; those of the other providers, and the tool spans, have `ctxflow.instrumentation.llphant`. LLPhant requires `openai-php/client` `^0.19.2`, so the dev tree of this package (and the tier 2 scenarios) run on 0.19.x. Development: the dev tree needs `ext-gd`, `ext-dom`, `ext-zip` and `ext-xml` (LLPhant pulls `phpoffice/phpword`); `make test-php-latest` runs the checks on the latest `openai-php/client` and the latest Guzzle (8), without LLPhant and Prism (their scenarios are skipped). See [LLPhant](https://docs.ctxflow.sh/instrument/php/#llphant) and `examples/php/llphant/`.

**Laravel Prism** is in its own package, `ctxflow/otel-prism` (ctxflow for Laravel/Prism, `packages/otel-prism/`): it needs `illuminate/support` for its Laravel service provider, which `ctxflow/otel` must not require. It makes a `chat` span per LLM call (one per entry of the `steps` of a Prism call) and an `execute_tool <name>` span per tool run: the instrumentation wraps the tools of the request for the call, so each tool span has its real start and end, is current while the tool runs, and gets the id of the tool call of the model it matches. Prism gives no time per step: a step ends where its first tool started and the next one starts where its last tool ended, or, when that is not known, the wall time of the call is split equally between the steps. A tool declared `concurrent()` runs in another process and gets no span. The answer of Anthropic's tool strategy for structured output is given once, as the output text, not also as a tool call. Details in [`packages/otel-prism`](../otel-prism/README.md).

**`neuron-core/neuron-ai`** (4.x only, MIT): `Ctxflow\Otel\Instrumentation\Neuron\NeuronInstrumentation::instrument($agent)` subscribes a listener to the agent and makes an `invoke_agent` span for each run, a `chat` span for each model call and an `execute_tool` span for each tool call. Why events: Neuron emits typed observability events (PSR-14, one dispatcher for each agent) and `Agent::subscribe()` is its public API, so this needs no patching and no PHP extension, and it covers every provider of Neuron (the model call is read from Neuron's own `Message` and `Usage`, not from HTTP bodies). The run makes its own `invoke_agent` span, so `agentTurn()` is not needed; inside `agentTurn()` no second one is made. The package conflicts with `neuron-core/neuron-ai` below 4.0 and from 5.0. Every 4.x release is MIT-licensed (checked up to 4.1.39); the suite runs against 4.1.x. Limits: (1) a failing tool in a parallel batch (`parallelToolCalls()`) ends its span with ERROR and `error.type` set to the class of the exception, the other tools of the batch end without a status, and the agent span ends with ERROR. Neuron reports the failure only in the message of the exception ("Tool NAME failed with CLASS: ..."), and the instrumentation reads the tool name from it; if the batch has several calls of the same tool, which one failed is not known, so none of them is marked (the agent span still ends with ERROR). (2) The `Summarization` middleware calls the provider directly and Neuron emits no event for that call and keeps neither its usage nor its response (only the summary text goes to the history), so its model call and tokens are not traced: Neuron has no public hook for them. The only public point is the HTTP client of the provider, which this instrumentation does not use by design. See [Neuron AI](https://docs.ctxflow.sh/instrument/php/#neuron-ai) and `examples/php/neuron/`.

## Notes

- `OTEL_TRACES_EXPORTER` defaults to `otlp_proto_http` (an alias of `otlp` that the SDK registers), `OTEL_EXPORTER_OTLP_PROTOCOL` to `http/protobuf`, metrics and logs to `none`. A value you set wins.
- No limit on the attributes of a span (the OpenTelemetry default is 128): ctxflow uses `PHP_INT_MAX`, unless you set `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` or `OTEL_ATTRIBUTE_COUNT_LIMIT`.
- No resource detectors (host, process): the resource is the service, `OTEL_RESOURCE_ATTRIBUTES`, `telemetry.sdk.*` and `telemetry.distro.*`. `OTEL_PHP_DETECTORS` is ignored.
- A provider you build yourself is not supported (PHP providers do not take processors after they are built): use `init()` or the zero-code start. If the app already installed a real global tracer provider, `init()` throws `RuntimeException` and the zero-code start logs one warning and installs nothing (only when the provider exists before the autoloader runs; in the usual order, autoloader first and the app's provider after, ctxflow cannot warn). `OTEL_SDK_DISABLED` and `OTEL_CONFIG_FILE` make `init()` throw.
- The zero-code start never breaks the app: any failure (for example a provider the app installed) is logged once and ctxflow installs nothing. It also skips what the OpenTelemetry autoloader skips: `OTEL_PHP_EXCLUDED_URLS`, excluded request headers and Composer scripts. `init()` throws on such a failure.
- Call `init()` outside any active scope (not inside `conversation()` or a span): the provider is registered in the current OpenTelemetry context and would be lost when that scope ends.
- Composer plugins: an app that requires `ctxflow/otel` must allow `tbachert/spi` and `php-http/discovery` in `config.allow-plugins` (the OpenTelemetry SDK needs both).
- Zero code replaces the initializer of the OpenTelemetry autoloader. The automatic root span (`OTEL_PHP_TRANSACTION_SPAN_ENABLED`) is started before ctxflow loads and is not part of the ctxflow pipeline.

## Development

```sh
composer install          # in this directory
php tests/vectors.php     # tier 1: the vectors of packages/semconv/src/ctxflow_semconv/conformance
vendor/bin/phpstan analyse && vendor/bin/php-cs-fixer fix --dry-run --diff
```

Tier 2 (scenarios, `openai-php-chat`, `llphant-chat` and `llphant-providers` with the real libraries, and `neuron-php-agent` with real Neuron AI, and `prism-openai-chat` with real Laravel Prism through `ctxflow/otel-prism`, against local stubs of the provider APIs): `uv run python conformance/harness.py compare php` from the repository root. Apache-2.0.
