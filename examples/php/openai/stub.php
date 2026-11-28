<?php

declare(strict_types=1);

/**
 * Router of a tiny stub of the OpenAI API (chat completions and Responses), so that app.php runs offline:
 *   php -S 127.0.0.1:8089 examples/php/openai/stub.php
 */

header('Content-Type: application/json');
$uri = $_SERVER['REQUEST_URI'] ?? null;
$path = is_string($uri) ? parse_url($uri, PHP_URL_PATH) : null;
$request = json_decode((string) file_get_contents('php://input'), true);
if (!is_string($path) || !is_array($request)) {
    http_response_code(400);
    echo '{"error":{"message":"bad request","type":"invalid_request_error"}}';

    return;
}
$model = is_string($request['model'] ?? null) ? $request['model'] : 'stub-model';
if (str_ends_with($path, '/chat/completions')) {
    $messages = is_array($request['messages'] ?? null) ? $request['messages'] : [];
    $last = end($messages);
    $asked = is_array($last) && is_string($last['content'] ?? null) ? $last['content'] : '';
    echo json_encode([
        'id' => 'chatcmpl-stub', 'object' => 'chat.completion', 'created' => 1767225600, 'model' => $model,
        'choices' => [['index' => 0, 'message' => ['role' => 'assistant', 'content' => "Stub answer to: $asked"], 'logprobs' => null, 'finish_reason' => 'stop']],
        'usage' => ['prompt_tokens' => 12, 'completion_tokens' => 8, 'total_tokens' => 20],
    ], JSON_THROW_ON_ERROR);
} elseif (str_ends_with($path, '/responses')) {
    $input = $request['input'] ?? null;
    if (is_array($input)) { // a list of messages (Laravel Prism): the last one, as text or as a list of text parts
        $last = end($input);
        $content = is_array($last) ? ($last['content'] ?? null) : null;
        $first = is_array($content) ? reset($content) : null;
        $input = is_string($content) ? $content : (is_array($first) ? ($first['text'] ?? null) : null);
    }
    $asked = is_string($input) ? $input : '';
    echo json_encode([
        'id' => 'resp_stub', 'object' => 'response', 'created_at' => 1767225600, 'status' => 'completed', 'error' => null,
        'incomplete_details' => null, 'instructions' => null, 'max_output_tokens' => null, 'model' => $model,
        'output' => [['type' => 'message', 'id' => 'msg_stub', 'status' => 'completed', 'role' => 'assistant',
            'content' => [['type' => 'output_text', 'text' => "Stub answer to: $asked", 'annotations' => []]]]],
        'parallel_tool_calls' => true, 'previous_response_id' => null, 'reasoning' => ['effort' => null, 'generate_summary' => null],
        'store' => true, 'temperature' => 0.7, 'text' => ['format' => ['type' => 'text']], 'tool_choice' => 'auto', 'tools' => [],
        'top_p' => 0.9, 'truncation' => 'disabled',
        'usage' => ['input_tokens' => 12, 'input_tokens_details' => ['cached_tokens' => 0], 'output_tokens' => 8, 'output_tokens_details' => ['reasoning_tokens' => 0], 'total_tokens' => 20],
        'user' => null, 'metadata' => [],
    ], JSON_THROW_ON_ERROR);
} else {
    http_response_code(404);
    echo '{"error":{"message":"not found","type":"invalid_request_error"}}';
}
