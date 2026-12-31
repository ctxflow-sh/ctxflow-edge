<?php

declare(strict_types=1);

/**
 * Router of a tiny stub of the OpenAI Responses and embeddings APIs, so that app.php runs offline:
 *   php -S 127.0.0.1:8091 examples/php/laravel-ai/stub.php
 * A request that offers tools and does not end with a tool result is answered with a call of the first
 * tool; any other request gets a text answer. With `stream` the answer is sent as server-sent events.
 */

$uri = $_SERVER['REQUEST_URI'] ?? null;
$path = is_string($uri) ? (string) parse_url($uri, PHP_URL_PATH) : '';
$request = json_decode((string) file_get_contents('php://input'), true);
if (!is_array($request) || (!str_ends_with($path, '/responses') && !str_ends_with($path, '/embeddings'))) {
    http_response_code(404);
    echo '{"error":{"message":"not found","type":"invalid_request_error"}}';

    return;
}
$model = is_string($request['model'] ?? null) ? $request['model'] : 'stub-model';
if (str_ends_with($path, '/embeddings')) {
    header('Content-Type: application/json');
    echo json_encode(['object' => 'list', 'model' => $model, 'data' => [['object' => 'embedding', 'index' => 0, 'embedding' => [0.1, 0.2]]], 'usage' => ['prompt_tokens' => 3, 'total_tokens' => 3]], JSON_THROW_ON_ERROR);

    return;
}
$input = is_array($request['input'] ?? null) ? $request['input'] : [];
$last = end($input);
$tools = is_array($request['tools'] ?? null) ? $request['tools'] : [];
$tool = is_array($tools[0] ?? null) ? $tools[0]['name'] ?? null : null;
$callsTool = is_string($tool) && !(is_array($last) && ($last['type'] ?? null) === 'function_call_output');
$id = bin2hex(random_bytes(8));
$answer = 'It has a two year limited warranty.';
$arguments = '{"product":"Aurora kettle"}';
$item = $callsTool
    ? ['type' => 'function_call', 'id' => "fc_$id", 'call_id' => "call_$id", 'name' => $tool, 'arguments' => $arguments, 'status' => 'completed']
    : ['type' => 'message', 'id' => "msg_$id", 'role' => 'assistant', 'status' => 'completed', 'content' => [['type' => 'output_text', 'text' => $answer, 'annotations' => []]]];
$response = ['id' => "resp_$id", 'object' => 'response', 'status' => 'completed', 'model' => $model, 'output' => [$item], 'usage' => ['input_tokens' => 24, 'output_tokens' => 9]];
if (($request['stream'] ?? false) !== true) {
    header('Content-Type: application/json');
    echo json_encode($response, JSON_THROW_ON_ERROR);

    return;
}
header('Content-Type: text/event-stream');
$events = [['type' => 'response.created', 'response' => ['id' => $response['id'], 'model' => $model]]];
if ($callsTool) {
    $events[] = ['type' => 'response.output_item.added', 'output_index' => 0, 'item' => $item];
    $events[] = ['type' => 'response.function_call_arguments.done', 'item_id' => $item['id'], 'arguments' => $arguments];
    $events[] = ['type' => 'response.output_item.done', 'output_index' => 0, 'item' => $item];
} else {
    $events[] = ['type' => 'response.output_text.delta', 'item_id' => $item['id'], 'delta' => $answer];
    $events[] = ['type' => 'response.output_text.done', 'item_id' => $item['id'], 'text' => $answer];
}
$events[] = ['type' => 'response.completed', 'response' => $response];
foreach ($events as $event) {
    echo 'data: ' . json_encode($event, JSON_THROW_ON_ERROR) . "\n\n";
    flush();
}
