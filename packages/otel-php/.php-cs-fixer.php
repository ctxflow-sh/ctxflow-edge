<?php

declare(strict_types=1);

$finder = PhpCsFixer\Finder::create()
    ->in([__DIR__ . '/src', __DIR__ . '/tests'])
    ->append([
        __DIR__ . '/../../conformance/drivers/php/run.php',
        __DIR__ . '/../../conformance/drivers/php/prompt_run.php',
        __DIR__ . '/../../conformance/drivers/php/openai-stub.php',
        __DIR__ . '/../../examples/php/agent.php',
    ])
    ->exclude('vendor')
    ->name('*.php');

return (new PhpCsFixer\Config())
    ->setRiskyAllowed(true)
    ->setRules([
        '@PER-CS' => true,
        'declare_strict_types' => true,
        'strict_param' => true,
    ])
    ->setFinder($finder);
