# Ingestion example: reference pipeline migrated to the ctxflow extras

Validated by running this example. From the repo root:

```sh
uv run python examples/ingest/measure.py               # all modes, ~45 s
uv sync --all-packages --group docling                 # optional: enables the Docling run
uv run python examples/ingest/run_llamaindex.py --ids deterministic --level 0   # one mode
```

## What it is

The reference scenario (`make ingest-all`: v1, v1 again, v2, v3) on the corpus in
`corpus/` (284 KB, invented content, no secrets). The pipeline code has no spans, no C1 metadata and no id code
(`measure.py` greps the pipeline code for span, tracer and C1 code, and checks that every `ingest.*` span has the extras' tracer as instrumentation scope).

| File | Role |
|---|---|
| `ingest_pipeline.py` | LlamaIndex pipeline: readers, `SentenceSplitter(128, 20)`, embeddings, `IngestionPipeline` with docstore `UPSERTS_AND_DELETE` over persisted `SimpleDocumentStore` + `SimpleVectorStore` |
| `run_llamaindex.py` | One id mode and level (0: `init()` only; 1: `init()` + `ctxflow_transformations`) and parser (`lightweight`, `docling`) |
| `run_unstructured.py` | the reference `unstructured-ingest` pipeline (fast, `by_title` 500/150) from Python into local JSON files |
| `ingest_metrics.py` | M1/M2 from the persisted index, in-memory span exporter, content check |
| `measure.py` | Runs every mode (one process each: the id mode is read once, by `init()`) and prints the tables |

Metric definitions (as the reference): **M1** = chunks ever seen in the index (deleted ones included,
history of every ingest) that have `ctxflow.source_id` and `ctxflow.source_version` / chunks ever
seen. **M2** = chunks of the re-ingested version valid before the forced re-ingest of v1 that
are still in the index, with the same id, after it / chunks of that version before.

## Results

| Path | ids | M1 | M2 | Ref. M1 | Ref. M2 |
|---|---|---|---|---|---|
| LlamaIndex level 0 | default | 245/245 = 100 % | 0/87 = 0 % | 245/245 | 0/87 |
| LlamaIndex level 1 | default | 245/245 = 100 % | 0/87 = 0 % | 245/245 | 0/87 |
| LlamaIndex level 0 | deterministic | 158/158 = 100 % | 87/87 = 100 % | 158/158 | 87/87 |
| LlamaIndex level 1 | deterministic | 158/158 = 100 % | 87/87 = 100 % | 158/158 | 87/87 |
| LlamaIndex level 0 + Docling | default | 245/245 = 100 % | 0/87 = 0 % | 245/245 | 0/87 |
| LlamaIndex level 0 + Docling | deterministic | 158/158 = 100 % | 87/87 = 100 % | 158/158 | 87/87 |
| Unstructured pipeline (md only) | default | 109/109 = 100 % | 85/85 = 100 % | 129/129 (1) | 101/101 (1) |
| Unstructured pipeline (md only) | deterministic | 263/263 = 100 % | 85/85 = 100 % | n/a | n/a |

(1) Reference Unstructured scenario: md + pdf + docx, `source_version` = file mtime, pgvector. Not
comparable (see differences).

The LlamaIndex numbers equal the reference exactly, including 88 live chunks after v3 and the 87
chunks of v1 in the re-ingest. `measure.py` exits 1 if any M1 is not 100 %, a deterministic M2 is
not 100 %, a LlamaIndex row differs from the reference, there is a content leak, an `ingest.*` span
comes from another tracer than the extras (`ctxflow_otel.ingest`), or the pipeline code has span,
tracer or C1 code.

Spans per run, LlamaIndex level 0 (same in every mode): `ingest.run` 4, `ingest.parse` 57,
`ingest.chunk` 39, `ingest.embed` 4, `ingest.upsert` 4. Level 1 runs with the level-0 handler
uninstalled, so only `ctxflow_transformations` stamps chunks: C1, ids and `ingest.chunk` (39) are
the same, and `ingest.parse` (57) comes from `load_documents`. There are no `ingest.run`, `embed`
or `upsert` spans, because those come from the level-0 handler. Unstructured: `ingest.run` 4,
`ingest.parse` 49, `ingest.chunk` 49, `ingest.upsert` 49. Content check: 0 content keys on any
span, event or link, and no value shares a 32-character window (overlapping, whitespace
normalized) with the text of any chunk (every chunk of every run, on the raw spans of the in-memory
exporter, as the SDK produced them).

## Differences from the reference pipeline (honest notes)

- **Embeddings:** the reference used `intfloat/multilingual-e5-small` (needs torch); here
  `MockEmbedding(384)` (constant vectors). M1 and M2 do not depend on the vectors, retrieval
  quality is not measured here.
- **Vector store:** `SimpleVectorStore` (+ `SimpleDocumentStore`) persisted as JSON in a temp
  directory, not pgvector. Idempotence by document hash comes from the docstore upsert strategy;
  the reference did it with a hash query and delete + insert.
- **Parser:** the default path reads md as text, PDF with pypdf and DOCX from its XML (the
  Docling-free route; `pypdf` is now an explicit dev dependency, it was already transitive). The
  Docling run (optional, `--group docling`, OCR and table models off) gives the same counts here.
  The reference always used Docling converting to Markdown.
- **`source_id` keeps the extension** (`politicas/vacaciones.md`); the reference dropped it
  (`politicas/vacaciones`). Chunker version is the extra's, not `docling-<ver>/llamaindex-sentence-128-20`.
- **Span kinds:** the LlamaIndex extra does not emit `ingest.document` or `ingest.delete` (no
  hook; documented in the README). The deleted v3 document (`coche-empresa`) is still removed from
  the index by the docstore strategy, without a span. The reference emitted both by hand.
  (Note, 2026-12-14: this changed. The extra now emits `ingest.delete` for vector store deletes,
  including the one a docstore upsert makes; `ingest.document` is still not emitted. The results
  above were not re-run.)
- **Unstructured:** md files only (the installed extra is `unstructured[md]`), no embedding
  step, local JSON destination instead of postgres, and every run reprocesses all files (the
  pipeline has no incremental mode). `source_version` is the corpus label (`with source_version`),
  not the mtime. With deterministic ids every file gets new ids in each version
  (the version is in the id), which is why M1's denominator (263) is larger than the default one (109):
  the library's own default ids do not depend on the version. M2 is 100 % in default mode as well
  because the pipeline re-hashes ids from content (as measured in the Unstructured reference run).
- **87 and 88:** 87 is all the chunks of v1 in the index before the forced re-ingest of v1 (the
  `before` snapshot). 88 is the number of live chunks after v3.

## Findings (library behaviour, not the extras)

- `unstructured_ingest.processes.connectors` must be imported before `Pipeline.from_configs`
  (empty destination registry otherwise), and `destination_connection_config` must be left out of
  `from_configs` for the local destination (library behaviour, not the extra).
