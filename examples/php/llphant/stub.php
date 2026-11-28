<?php

declare(strict_types=1);

/**
 * Router of a tiny stub of the OpenAI chat completions API, so that app.php runs offline: the first request of a
 * turn gets a tool call (`lookup_warranty`), the one with the tool result gets the final answer.
 *   php -S 127.0.0.1:8090 examples/php/llphant/stub.php
 */

header('Content-Type: application/json');
$request = json_decode((string) file_get_contents('php://input'), true);
$uri = $_SERVER['REQUEST_URI'] ?? null;
$path = is_string($uri) ? parse_url($uri, PHP_URL_PATH) : null;
if (!is_string($path) || !str_ends_with($path, '/chat/completions') || !is_array($request)) {
    http_response_code(404);
    echo '{"error":{"message":"not found","type":"invalid_request_error"}}';

    return;
}
$model = is_string($request['model'] ?? null) ? $request['model'] : 'stub-model';
$messages = is_array($request['messages'] ?? null) ? $request['messages'] : [];
$last = end($messages);
$tool = is_array($last) && ($last['role'] ?? null) === 'tool';
$asked = '';
foreach ($messages as $message) {
    if (is_array($message) && ($message['role'] ?? null) === 'user' && is_string($message['content'] ?? null)) {
        $asked = $message['content'];
    }
}
$product = str_contains($asked, 'toaster') ? 'Aurora toaster' : 'Aurora kettle';
$answer = $tool
    ? ['role' => 'assistant', 'content' => "The $product has a two year limited warranty."]
    : ['role' => 'assistant', 'content' => null, 'tool_calls' => [['id' => 'call_stub', 'type' => 'function', 'function' => ['name' => 'lookup_warranty', 'arguments' => json_encode(['product' => $product], JSON_THROW_ON_ERROR)]]]];
echo json_encode([
    'id' => 'chatcmpl-stub', 'object' => 'chat.completion', 'created' => 1767225600, 'model' => $model,
    'choices' => [['index' => 0, 'message' => $answer, 'logprobs' => null, 'finish_reason' => $tool ? 'stop' : 'tool_calls']],
    'usage' => ['prompt_tokens' => 20, 'completion_tokens' => 10, 'total_tokens' => 30],
], JSON_THROW_ON_ERROR);
