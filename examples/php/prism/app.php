<?php

declare(strict_types=1);

/**
 * An agent that calls OpenAI through Laravel Prism; ctxflow traces the calls. From the repository root:
 *   composer install --working-dir=examples/php
 *   php -S 127.0.0.1:8089 examples/php/openai/stub.php &      # offline stub (also used by the OpenAI example)
 *   OPENAI_BASE_URI=http://127.0.0.1:8089/v1 OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
 *     OTEL_SERVICE_NAME=php-prism php examples/php/prism/app.php
 * With a real key: set OPENAI_API_KEY and leave OPENAI_BASE_URI unset.
 *
 * In a Laravel app none of the container lines below exist: package discovery registers
 * CtxflowPrismServiceProvider (`composer require ctxflow/otel-prism`), so the only ctxflow line is `Ctxflow::init()` (in a service provider
 * or `bootstrap/app.php`). This script has no Laravel app, so it builds the smallest container itself.
 */

require __DIR__ . '/../vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\Prism\CtxflowPrismServiceProvider;
use Illuminate\Config\Repository;
use Illuminate\Foundation\Application;
use Illuminate\Support\Facades\Facade;
use Prism\Prism\Facades\Prism;
use Prism\Prism\PrismServiceProvider;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

Ctxflow::init();

$app = new Application(sys_get_temp_dir());
Facade::setFacadeApplication($app);
$app->instance('config', new Repository([]));
$app->register(PrismServiceProvider::class);
$app->register(CtxflowPrismServiceProvider::class); // what Laravel does by itself in a real app

$baseUri = getenv('OPENAI_BASE_URI');
$provider = ['api_key' => getenv('OPENAI_API_KEY') ?: 'sk-stub'] + ($baseUri === false || $baseUri === '' ? [] : ['url' => $baseUri]);

foreach (['How long is the warranty on the Aurora kettle?', 'And can I return it?'] as $turn => $question) {
    // agentTurn() is one agent turn: the core makes the turn of the conversation from its span.
    conversation(fn() => agentTurn(function () use ($provider, $question): void {
        $reply = Prism::text()->using('openai', 'gpt-4o-mini', $provider)->withSystemPrompt('You answer in one sentence.')->withPrompt($question)->asText();
        echo $reply->text, "\n";
    }, 'support-bot'), 'conv-prism-1', userId: 'u1', turn: $turn);
}
// No shutdown call: the spans are flushed when the script ends.
