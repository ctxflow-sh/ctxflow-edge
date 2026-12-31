<?php

declare(strict_types=1);

/**
 * An agent of the Laravel AI SDK (with a tool and a remembered conversation), a streamed run and an
 * embeddings request; ctxflow traces them. From the repository root (PHP 8.3+ with pdo_sqlite):
 *   composer install --working-dir=examples/php/laravel-ai
 *   php -S 127.0.0.1:8091 examples/php/laravel-ai/stub.php &      # offline stub; skip it to call OpenAI
 *   OPENAI_URL=http://127.0.0.1:8091/v1 OPENAI_API_KEY=sk-stub OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
 *     OTEL_SERVICE_NAME=php-laravel-ai php examples/php/laravel-ai/app.php
 * With a real key: set OPENAI_API_KEY and leave OPENAI_URL unset.
 *
 * The only ctxflow code is `Ctxflow::init()` in the `register()` of a service provider:
 * `composer require ctxflow/otel-laravel-ai` does the rest by package discovery. This one file stands for
 * the files of a Laravel app (its provider, agent, tool and the command that runs them).
 */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Illuminate\Contracts\Console\Kernel;
use Illuminate\Contracts\JsonSchema\JsonSchema;
use Illuminate\Foundation\Application;
use Illuminate\Support\ServiceProvider;
use Laravel\Ai\Concerns\RemembersConversations;
use Laravel\Ai\Contracts\Agent;
use Laravel\Ai\Contracts\Conversational;
use Laravel\Ai\Contracts\HasTools;
use Laravel\Ai\Contracts\Tool;
use Laravel\Ai\Embeddings;
use Laravel\Ai\Promptable;
use Laravel\Ai\Tools\Request;
use Symfony\Component\Console\Input\ArgvInput;

final class CtxflowServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        Ctxflow::init();
    }
}

final class User
{
    public int $id = 42;
}

final class LookupWarranty implements Tool
{
    public function description(): string
    {
        return 'Look up the warranty terms of a product.';
    }

    /** @return array<string, Illuminate\JsonSchema\Types\Type> */
    public function schema(JsonSchema $schema): array
    {
        return ['product' => $schema->string()->description('The product name.')->required()];
    }

    public function handle(Request $request): string
    {
        return $request->string('product') . ': two year limited warranty.';
    }
}

final class SupportAgent implements Agent, Conversational, HasTools
{
    use Promptable;
    use RemembersConversations;

    public function instructions(): string
    {
        return 'You answer questions about the Aurora products. Use the tool for facts.';
    }

    /** @return list<Tool> */
    public function tools(): array
    {
        return [new LookupWarranty()];
    }
}

// A throwaway database for the conversation store of laravel/ai.
$database = sys_get_temp_dir() . '/ctxflow-example-laravel-ai-' . getmypid() . '.sqlite';
touch($database);
putenv('DB_CONNECTION=sqlite');
putenv("DB_DATABASE=$database");
putenv('LOG_CHANNEL=stderr');

$app = Application::configure(basePath: __DIR__)->withProviders([CtxflowServiceProvider::class])->create();
$kernel = $app->make(Kernel::class);
try {
    $kernel->bootstrap();
    $kernel->call('migrate', ['--force' => true, '--realpath' => true, '--path' => __DIR__ . '/vendor/laravel/ai/database/migrations']);

    // Turn 1: a tool call. Both turns are one conversation, with the id and the participant of laravel/ai.
    $first = (new SupportAgent())->forUser(new User())->prompt('How long is the warranty on the Aurora kettle?', model: 'gpt-4o-mini');
    echo $first->text, "\n";

    // Turn 2, streamed: its span ends when the stream has been read.
    $stream = (new SupportAgent())->continue((string) $first->conversationId, as: new User())->stream('And on the Aurora toaster?', model: 'gpt-4o-mini');
    foreach ($stream as $event) {
        // a real app sends the events to the browser
    }
    echo $stream->text, "\n";

    echo count(Embeddings::for(['Aurora kettle'])->generate()->embeddings), " embedding\n";
} finally {
    // As the end of a request or command does; no shutdown call, the spans are flushed when the script ends.
    $kernel->terminate(new ArgvInput(), 0);
    unlink($database);
}
