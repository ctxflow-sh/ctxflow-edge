"""M1/M2 and span checks for the ingestion example (the spike's definitions, from the index)."""

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ctxflow_semconv import SOURCE_ID, SOURCE_VERSION, is_content_key
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

Snapshot = Mapping[str, Mapping[str, Any]]  # chunk id -> chunk metadata


@dataclass
class Ledger:
    """Every chunk ever seen in the index, deleted ones included (the spike's M1 history)."""

    seen: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    reingests: list[tuple[int, int]] = field(default_factory=list)  # (kept ids, ids before)

    def observe(self, snapshot: Snapshot) -> None:
        """Add the chunks of the index as it is now."""
        for chunk_id, metadata in snapshot.items():
            self.seen.setdefault(chunk_id, metadata)

    def m1(self) -> tuple[int, int]:
        """Chunks seen with source id and source version, chunks seen."""
        covered = sum(
            1 for meta in self.seen.values() if meta.get(SOURCE_ID) and meta.get(SOURCE_VERSION)
        )
        return covered, len(self.seen)

    def m2(self) -> tuple[int, int]:
        """Chunks of the re-ingested version that keep their id, chunks of it before."""
        return sum(kept for kept, _ in self.reingests), sum(before for _, before in self.reingests)

    def record_reingest(self, before: Snapshot, after: Snapshot, version: str) -> None:
        """M2: chunks of `version` valid before a re-ingest of it that are still there after."""
        ids = {i for i, meta in before.items() if meta.get(SOURCE_VERSION) == version}
        self.reingests.append((len(ids & set(after)), len(ids)))


def vector_store_snapshot(path: Path) -> Snapshot:
    """The chunks in a persisted `SimpleVectorStore` file, with their metadata."""
    if not path.exists():
        return {}
    stored = json.loads(path.read_text())
    metadata = stored["metadata_dict"]
    return {chunk_id: metadata.get(chunk_id, {}) for chunk_id in stored["embedding_dict"]}


def format_ratio(hits: int, total: int) -> str:
    """`hits/total = pct %`."""
    return f"{hits}/{total} = {100 * hits / total:.1f} %" if total else "0/0"


class SpanCapture:
    """An in-memory exporter on the provider ctxflow installed (raw spans, before any custody)."""

    def __init__(self, provider: TracerProvider) -> None:
        self.exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(self.exporter))

    def spans(self) -> list[ReadableSpan]:
        """The finished spans so far."""
        return list(self.exporter.get_finished_spans())

    def counts(self) -> dict[str, int]:
        """Spans per `ingest.*` name."""
        names = Counter(s.name for s in self.spans() if s.name.startswith("ingest."))
        return dict(sorted(names.items()))

    def leaks(self, chunk_texts: Iterable[str]) -> list[str]:
        """Custody check: span keys that are content keys, or values that hold chunk text."""
        probes = {t.strip()[:40] for t in chunk_texts if len(t.strip()) >= 20}
        found: list[str] = []
        for span in self.spans():
            for key, value in (span.attributes or {}).items():
                if is_content_key(key):
                    found.append(f"{span.name}: content key {key}")
                strings = [value] if isinstance(value, str) else []
                if isinstance(value, tuple):
                    strings = [v for v in value if isinstance(v, str)]
                if any(p in s for s in strings for p in probes):
                    found.append(f"{span.name}: chunk text in {key}")
        return found
