<?php

declare(strict_types=1);

/**
 * Router of a local stub of the OpenAI API, for `php -S` (the PHP driver starts it). It answers
 * `POST .../chat/completions` and `.../responses` with the canned answer of the scenario
 * (`stub.openai[<model of the request>]`, scenario path in `CTXFLOW_STUB_SCENARIO`) and refuses the rest.
 * A request whose last message (chat) or input item (Responses) is a tool result gets `stub.openai["<model>+tool_result"]`
 * when the scenario has it, so a tool round trip needs no state in the stub.
 * A request with `"stream": true` gets the `stream` of that answer as server-sent events: every item of `stream.events`
 * as one `data:` event, then (only when the request has `stream_options.include_usage`) `stream.usage`, then `data: [DONE]`.
 * The events go out one by one with a flush, as a real server sends them.
 */

function reply(int $status, mixed $body): bool
{
    http_response_code($status);
    header('Content-Type: application/json');
    echo json_encode($body, JSON_THROW_ON_ERROR);

    return true;
}

/** @param array<mixed> $stream the `stream` of a canned answer */
function replyStream(array $stream, bool $withUsage): bool
{
    header('Content-Type: text/event-stream');
    header('Cache-Control: no-cache');
    $events = is_array($stream['events'] ?? null) ? $stream['events'] : [];
    if ($withUsage && isset($stream['usage'])) {
        $events[] = $stream['usage'];
    }
    foreach ($events as $event) {
        echo 'data: ' . json_encode($event, JSON_THROW_ON_ERROR) . "\n\n";
        flush();
    }
    echo "data: [DONE]\n\n";

    return true;
}

$uri = $_SERVER['REQUEST_URI'] ?? null;
$path = is_string($uri) ? parse_url($uri, PHP_URL_PATH) : null;
if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' || !is_string($path) || !preg_match('#/(chat/completions|responses)$#', $path)) {
    return reply(404, ['error' => ['message' => 'not found', 'type' => 'invalid_request_error']]);
}
$request = json_decode((string) file_get_contents('php://input'), true);
$scenario = json_decode((string) file_get_contents((string) getenv('CTXFLOW_STUB_SCENARIO')), true);
$model = is_array($request) ? ($request['model'] ?? null) : null;
$openai = is_array($scenario) && is_array($scenario['stub'] ?? null) && is_array($scenario['stub']['openai'] ?? null) ? $scenario['stub']['openai'] : [];
$messages = is_array($request) && is_array($request['messages'] ?? null) ? $request['messages'] : [];
$last = end($messages);
$afterTool = is_array($last) && ($last['role'] ?? null) === 'tool';
$input = is_array($request) && is_array($request['input'] ?? null) ? $request['input'] : [];
$lastInput = end($input);
$afterTool = $afterTool || (is_array($lastInput) && ($lastInput['type'] ?? null) === 'function_call_output');
$afterToolAnswer = $afterTool && is_string($model) ? ($openai["$model+tool_result"] ?? null) : null;
$canned = is_string($model) ? ($afterToolAnswer ?? $openai[$model] ?? null) : null;

$streamOptions = is_array($request) && is_array($request['stream_options'] ?? null) ? $request['stream_options'] : [];
$streamed = is_array($request) ? ($request['stream'] ?? false) === true : false;
$canned = is_array($canned) ? $canned : [];
if ($streamed && is_array($canned['stream'] ?? null)) {
    return replyStream($canned['stream'], ($streamOptions['include_usage'] ?? false) === true);
}

return is_int($canned['status'] ?? null)
    ? reply($canned['status'], $canned['body'] ?? null)
    : reply(400, ['error' => ['message' => 'no canned answer for this model', 'type' => 'invalid_request_error']]);
