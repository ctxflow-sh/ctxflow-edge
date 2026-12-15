<?php

declare(strict_types=1);

/**
 * A Laravel Prism call with one tool: one agent turn, one tool round trip. A Laravel app gets
 * CtxflowPrismServiceProvider from package discovery; this script has no app, so it builds the
 * smallest container itself.
 */

require __DIR__ . '/vendor/autoload.php';

use Ctxflow\Otel\Ctxflow;
use Ctxflow\Otel\Instrumentation\Prism\CtxflowPrismServiceProvider;
use Illuminate\Config\Repository;
use Illuminate\Foundation\Application;
use Illuminate\Support\Facades\Facade;
use Prism\Prism\Facades\Prism;
use Prism\Prism\Facades\Tool;
use Prism\Prism\PrismServiceProvider;

use function Ctxflow\Otel\agentTurn;
use function Ctxflow\Otel\conversation;

/** The value of a required environment variable. */
function requiredEnv(string $name): string
{
    $value = getenv($name);
    if ($value === false || $value === '') {
        throw new RuntimeException("$name is not set");
    }

    return $value;
}

Ctxflow::init();

$app = new Application(sys_get_temp_dir());
Facade::setFacadeApplication($app);
$app->instance('config', new Repository([]));
$app->register(PrismServiceProvider::class);
$app->register(CtxflowPrismServiceProvider::class); // what Laravel does by itself in a real app

$lookup = Tool::as('lookup_policy')
    ->for('Looks up a product policy.')
    ->withStringParameter('query', 'The question about a product.')
    ->using(static fn(string $query): string => 'The Aurora kettle has a two year limited warranty. ' . $query);

conversation(fn() => agentTurn(function () use ($lookup): void {
    $reply = Prism::text()
        ->using('openai', 'gpt-4o-mini', ['api_key' => requiredEnv('OPENAI_API_KEY'), 'url' => requiredEnv('OPENAI_BASE_URL')])
        ->withSystemPrompt('You answer questions about the Aurora kettle. Use the tool for facts.')
        ->withPrompt('How long is the warranty on the Aurora kettle?')
        ->withTools([$lookup])
        ->withMaxSteps(3)
        ->asText();
    echo $reply->text, "\n";
}, 'support-bot'), requiredEnv('CTXFLOW_E2E_CONVERSATION'), endUserId: requiredEnv('CTXFLOW_E2E_USER'));
// No shutdown call: the spans are flushed when the script ends.
