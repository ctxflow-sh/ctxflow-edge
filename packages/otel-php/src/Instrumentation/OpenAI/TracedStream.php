<?php

declare(strict_types=1);

namespace Ctxflow\Otel\Instrumentation\OpenAI;

use Closure;
use Psr\Http\Message\StreamInterface;
use RuntimeException;
use Throwable;

/**
 * A PSR-7 body that passes every byte to the app untouched and shows a copy to `$onData` as it is read
 * (nothing is buffered here). `$onEnd` runs once: when the body is read to its end, closed, detached,
 * fails to read, or is dropped. It is not seekable: a streamed body is read once.
 *
 * @internal
 */
final class TracedStream implements StreamInterface
{
    private bool $ended = false;

    /**
     * @param Closure(string): bool $onData shows the bytes read; true when they were the end of the stream (the app may stop reading before the body is at its end)
     * @param Closure(?Throwable): void $onEnd the read error, if the end is a failure
     */
    public function __construct(
        private readonly StreamInterface $inner,
        private readonly Closure $onData,
        private readonly Closure $onEnd,
    ) {}

    public function __destruct()
    {
        $this->end(null);
    }

    public function __toString(): string
    {
        try {
            return $this->getContents();
        } catch (Throwable) {
            return '';
        }
    }

    public function close(): void
    {
        try {
            $this->inner->close();
        } finally {
            $this->end(null);
        }
    }

    public function detach()
    {
        try {
            return $this->inner->detach();
        } finally {
            $this->end(null);
        }
    }

    public function getSize(): ?int
    {
        return $this->inner->getSize();
    }

    public function tell(): int
    {
        return $this->inner->tell();
    }

    public function eof(): bool
    {
        $eof = $this->inner->eof();
        if ($eof) {
            $this->end(null);
        }

        return $eof;
    }

    public function isSeekable(): bool
    {
        return false;
    }

    public function seek(int $offset, int $whence = SEEK_SET): void
    {
        throw new RuntimeException('A streamed body cannot seek');
    }

    public function rewind(): void
    {
        throw new RuntimeException('A streamed body cannot seek');
    }

    public function isWritable(): bool
    {
        return false;
    }

    public function write(string $string): int
    {
        throw new RuntimeException('A streamed body is read only');
    }

    public function isReadable(): bool
    {
        return $this->inner->isReadable();
    }

    public function read(int $length): string
    {
        return $this->seen(fn(): string => $this->inner->read($length));
    }

    public function getContents(): string
    {
        return $this->seen(fn(): string => $this->inner->getContents());
    }

    /** @return mixed */
    public function getMetadata(?string $key = null)
    {
        return $this->inner->getMetadata($key);
    }

    /** @param Closure(): string $read */
    private function seen(Closure $read): string
    {
        try {
            $data = $read();
        } catch (Throwable $e) {
            $this->end($e);
            throw $e;
        }
        if (!$this->ended) {
            $over = $data !== '' && ($this->onData)($data);
            if ($over || $this->inner->eof()) {
                $this->end(null);
            }
        }

        return $data;
    }

    private function end(?Throwable $error): void
    {
        if (!$this->ended) {
            $this->ended = true;
            ($this->onEnd)($error);
        }
    }
}
