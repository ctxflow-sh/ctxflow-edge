<?php

declare(strict_types=1);

/**
 * Router of a tiny stub of the OpenAI chat completions API, so that app.php runs offline:
 *   php -S 127.0.0.1:8090 examples/php/neuron/stub.php
 * A request that offers tools and has no tool result yet is answered with a call of the first tool;
 * any other request gets a text answer.
 */

header('Content-Type: application/json');
$uri = $_SERVER['REQUEST_URI'] ?? null;
$path = is_string($uri) ? parse_url($uri, PHP_URL_PATH) : null;
$request = json_decode((string) file_get_contents('php://input'), true);
if (!is_string($path) || !str_ends_with($path, '/chat/completions') || !is_array($request)) {
    http_response_code(404);
    echo '{"error":{"message":"not found","type":"invalid_request_error"}}';

    return;
}
$model = is_string($request['model'] ?? null) ? $request['model'] : 'stub-model';
$messages = is_array($request['messages'] ?? null) ? $request['messages'] : [];
$last = end($messages);
$tools = is_array($request['tools'] ?? null) ? $request['tools'] : [];
$first = is_array($tools[0] ?? null) && is_array($tools[0]['function'] ?? null) ? $tools[0]['function']['name'] ?? null : null;
if ($tools !== [] && is_string($first) && is_array($last) && ($last['role'] ?? null) !== 'tool') {
    $message = ['role' => 'assistant', 'content' => null, 'tool_calls' => [['id' => 'call_stub_1', 'type' => 'function', 'function' => ['name' => $first, 'arguments' => '{"product":"Aurora kettle"}']]]];
    $reason = 'tool_calls';
} else {
    $message = ['role' => 'assistant', 'content' => 'The Aurora kettle has a two year limited warranty.'];
    $reason = 'stop';
}
echo json_encode([
    'id' => 'chatcmpl-stub', 'object' => 'chat.completion', 'created' => 1767225600, 'model' => $model,
    'choices' => [['index' => 0, 'message' => $message, 'logprobs' => null, 'finish_reason' => $reason]],
    'usage' => ['prompt_tokens' => 12, 'completion_tokens' => 8, 'total_tokens' => 20],
], JSON_THROW_ON_ERROR);
