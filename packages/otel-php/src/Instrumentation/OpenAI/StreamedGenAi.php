<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

/**
 * Builds the GenAI response attributes of a streamed (SSE) chat completion or Responses API call, one
 * chunk of bytes at a time. It rebuilds the body that the same call would have returned without
 * streaming and hands it to `GenAi::responseAttributes()`, so both paths map alike. Token usage is
 * only what the stream carries (chat completions with `stream_options.include_usage`, the Responses
 * `response.completed` event); it is never estimated.
 *
 * @internal
 */
final class StreamedGenAi
{
    private string $buffer = '';

    private bool $done = false;
    private ?string $id = null;
    private ?string $model = null;

    /** @var array<mixed>|null */
    private ?array $usage = null;

    /** @var array<mixed>|null the final `response` object of a Responses stream */
    private ?array $final = null;

    /** @var array<mixed>|null */
    private ?array $error = null;

    /** @var array<int, array{role: ?string, content: string, refusal: string, finish: ?string, tools: array<int, array{id: ?string, name: ?string, arguments: string}>}> chat choices by index */
    private array $choices = [];

    /** @var array<int, array{text: string, refusal: string, call_id: ?string, name: ?string, arguments: string, call: bool}> Responses output items by index */
    private array $items = [];

    public function __construct(private readonly string $api) {}

    /**
     * Read the next bytes of the stream.
     *
     * @return bool true once the stream has said it is over: `[DONE]` (chat), a terminal `response.*` event or an
     *              `error` event (Responses). The app may never read to the end of the body, so this is the end of the call.
     */
    public function feed(string $chunk): bool
    {
        $this->buffer .= $chunk;
        if (!str_contains($chunk, "\n")) {
            return $this->done;
        }
        $lines = explode("\n", $this->buffer);
        $this->buffer = (string) array_pop($lines);
        foreach ($lines as $line) {
            $this->line(rtrim($line, "\r"));
        }

        return $this->done;
    }

    /**
     * The response attributes of what was read until now (call it when the stream has ended).
     *
     * @return array<non-empty-string, bool|int|string|list<string>>
     */
    public function attributes(): array
    {
        $this->line(rtrim($this->buffer, "\r"));
        $this->buffer = '';

        return GenAi::responseAttributes($this->api, $this->body());
    }

    /**
     * The provider error the stream carried (an `error` event or a `response.failed`): [code or type, message].
     *
     * @return array{string, string}|null
     */
    public function error(): ?array
    {
        $error = $this->error ?? Json::arr(($this->final ?? [])['error'] ?? null);

        return $error === [] ? null : [Json::str($error['code'] ?? null) ?? Json::str($error['type'] ?? null) ?? 'error', Json::str($error['message'] ?? null) ?? 'stream error'];
    }

    /**
     * An OpenAI event is one `data:` line, so it is used as soon as its line is complete: the app may stop
     * reading at `data: [DONE]`, before the blank line that follows it.
     */
    private function line(string $line): void
    {
        if (!str_starts_with($line, 'data:')) {
            return;
        }
        $payload = trim(substr($line, 5));
        if ($payload === '[DONE]') {
            $this->done = true;

            return;
        }
        $event = Json::decode($payload);
        if ($event !== null) {
            $this->event($event);
        }
    }

    /** @param array<mixed> $event */
    private function event(array $event): void
    {
        $error = Json::arr($event['error'] ?? null);
        if (($event['type'] ?? null) === 'error') { // Responses: the event is the error (`code`, `message`)
            $error = $event;
            $this->done = true;
        }
        if ($error !== []) {
            $this->error = $error;
            $this->done = true;
        }
        if ($this->api === GenAi::API_CHAT) {
            $this->chatChunk($event);
        } else {
            $this->responsesEvent($event);
        }
    }

    /** @param array<mixed> $chunk */
    private function chatChunk(array $chunk): void
    {
        $this->id ??= Json::str($chunk['id'] ?? null);
        $this->model = Json::str($chunk['model'] ?? null) ?? $this->model;
        $this->usage = Json::arr($chunk['usage'] ?? null) ?: $this->usage;
        foreach (Json::arr($chunk['choices'] ?? null) as $choice) {
            $choice = Json::arr($choice);
            $index = Json::int($choice['index'] ?? null) ?? 0;
            $slot = $this->choices[$index] ?? ['role' => null, 'content' => '', 'refusal' => '', 'finish' => null, 'tools' => []];
            $delta = Json::arr($choice['delta'] ?? null);
            $slot['role'] = Json::str($delta['role'] ?? null) ?? $slot['role'];
            $slot['content'] .= is_string($delta['content'] ?? null) ? $delta['content'] : '';
            $slot['refusal'] .= is_string($delta['refusal'] ?? null) ? $delta['refusal'] : '';
            $slot['finish'] = Json::str($choice['finish_reason'] ?? null) ?? $slot['finish'];
            foreach (Json::arr($delta['tool_calls'] ?? null) as $call) {
                $call = Json::arr($call);
                $function = Json::arr($call['function'] ?? null);
                $at = Json::int($call['index'] ?? null) ?? count($slot['tools']);
                $tool = $slot['tools'][$at] ?? ['id' => null, 'name' => null, 'arguments' => ''];
                $tool['id'] = Json::str($call['id'] ?? null) ?? $tool['id'];
                $tool['name'] = Json::str($function['name'] ?? null) ?? $tool['name'];
                $tool['arguments'] .= is_string($function['arguments'] ?? null) ? $function['arguments'] : '';
                $slot['tools'][$at] = $tool;
            }
            $this->choices[$index] = $slot;
        }
    }

    /** @param array<mixed> $event */
    private function responsesEvent(array $event): void
    {
        $type = Json::str($event['type'] ?? null) ?? '';
        $response = Json::arr($event['response'] ?? null);
        if ($response !== []) {
            $this->id = Json::str($response['id'] ?? null) ?? $this->id;
            $this->model = Json::str($response['model'] ?? null) ?? $this->model;
            if (in_array($type, ['response.completed', 'response.incomplete', 'response.failed'], true)) {
                $this->final = $response;
                $this->done = true;
            }

            return;
        }
        $at = Json::int($event['output_index'] ?? null) ?? 0;
        $item = $this->items[$at] ?? ['text' => '', 'refusal' => '', 'call_id' => null, 'name' => null, 'arguments' => '', 'call' => false];
        $added = Json::arr($event['item'] ?? null);
        if ($type === 'response.output_item.added' && ($added['type'] ?? null) === 'function_call') {
            $item['call'] = true;
            $item['call_id'] = Json::str($added['call_id'] ?? null);
            $item['name'] = Json::str($added['name'] ?? null);
        }
        $delta = is_string($event['delta'] ?? null) ? $event['delta'] : '';
        match ($type) {
            'response.output_text.delta' => $item['text'] .= $delta,
            'response.refusal.delta' => $item['refusal'] .= $delta,
            'response.function_call_arguments.delta' => $item['arguments'] .= $delta,
            default => null,
        };
        $this->items[$at] = $item;
    }

    /**
     * The body of the non-streamed call.
     *
     * @return array<mixed>
     */
    private function body(): array
    {
        $body = ['id' => $this->id, 'model' => $this->model, 'usage' => $this->usage ?? []];
        if ($this->api === GenAi::API_CHAT) {
            ksort($this->choices);
            $body['choices'] = array_map(static function (array $c): array {
                ksort($c['tools']);

                return [
                    'finish_reason' => $c['finish'],
                    'message' => [
                        'role' => $c['role'],
                        'content' => $c['content'],
                        'refusal' => $c['refusal'],
                        'tool_calls' => array_map(static fn(array $t): array => ['id' => $t['id'], 'function' => ['name' => $t['name'], 'arguments' => $t['arguments']]], array_values($c['tools'])),
                    ],
                ];
            }, array_values($this->choices));

            return $body;
        }
        if ($this->final !== null) {
            return $this->final + $body;
        }
        ksort($this->items); // no final event (a stream closed early): the output read so far, with no status
        $body['output'] = array_map(static fn(array $i): array => $i['call']
            ? ['type' => 'function_call', 'call_id' => $i['call_id'], 'name' => $i['name'], 'arguments' => $i['arguments']]
            : ['type' => 'message', 'content' => [['type' => 'output_text', 'text' => $i['text']], ['type' => 'refusal', 'refusal' => $i['refusal']]]], array_values($this->items));

        return $body;
    }
}
