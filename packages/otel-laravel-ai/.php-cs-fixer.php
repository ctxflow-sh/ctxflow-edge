<?php

declare(strict_types=1);

$finder = PhpCsFixer\Finder::create()
    ->in([__DIR__ . '/src', __DIR__ . '/../../examples/php/laravel-ai'])
    ->append([__DIR__ . '/../../conformance/drivers/php/laravel-ai.php', __DIR__ . '/../../conformance/drivers/php/laravel-ai-classes.php'])
    ->exclude(['vendor', 'bootstrap/cache'])
    ->name('*.php');

return (new PhpCsFixer\Config())
    ->setRiskyAllowed(true)
    ->setRules([
        '@PER-CS' => true,
        'declare_strict_types' => true,
        'strict_param' => true,
    ])
    ->setFinder($finder);
