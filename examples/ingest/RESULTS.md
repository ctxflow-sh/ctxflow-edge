# Ingestion example: spike pipeline migrated to the ctxflow extras

Spec: M10 T5 (SMART 1-3). Test plan: none, validated by running this example. From the repo root:

```sh
uv run python examples/ingest/measure.py               # all modes, ~45 s
uv sync --all-packages --group docling                 # optional: enables the Docling run
uv run python examples/ingest/run_llamaindex.py --ids deterministic --level 0   # one mode
```

## What it is

The spike scenario (`make ingest-all`: v1, v1 again, v2, v3) on the corpus of
`~/archive/ctxflow-spike/corpus` (copied to `corpus/`, 284 KB, invented content, no secrets; the
archive is not modified). The pipeline code has no spans, no C1 metadata and no id code
(`measure.py` greps it: 0 calls to `start_as_current_span`, `start_span` or `ingest_span`).

| File | Role |
|---|---|
| `ingest_pipeline.py` | LlamaIndex pipeline: readers, `SentenceSplitter(128, 20)`, embeddings, `IngestionPipeline` with docstore `UPSERTS_AND_DELETE` over persisted `SimpleDocumentStore` + `SimpleVectorStore` |
| `run_llamaindex.py` | One id mode and level (0: `init()` only; 1: `init()` + `ctxflow_transformations`) and parser (`lightweight`, `docling`) |
| `run_unstructured.py` | The spike's `unstructured-ingest` pipeline (fast, `by_title` 500/150) from Python into local JSON files |
| `ingest_metrics.py` | M1/M2 from the persisted index, in-memory span exporter, custody check |
| `measure.py` | Runs every mode (one process each: the id mode is read once, by `init()`) and prints the tables |

Metric definitions (as the spike): **M1** = chunks ever seen in the index (deleted ones included,
history of every ingest) that have `ctxflow.source_id` and `ctxflow.source_version` / chunks ever
seen. **M2** = chunks of the re-ingested version valid before the forced re-ingest of v1 that
are still in the index, with the same id, after it / chunks of that version before.

## Results

| Path | ids | M1 | M2 | Spike M1 | Spike M2 |
|---|---|---|---|---|---|
| LlamaIndex level 0 | default | 245/245 = 100 % | 0/87 = 0 % | 245/245 | 0/87 |
| LlamaIndex level 1 | default | 245/245 = 100 % | 0/87 = 0 % | 245/245 | 0/87 |
| LlamaIndex level 0 | deterministic | 158/158 = 100 % | 87/87 = 100 % | 158/158 | 87/87 |
| LlamaIndex level 1 | deterministic | 158/158 = 100 % | 87/87 = 100 % | 158/158 | 87/87 |
| LlamaIndex level 0 + Docling | default | 245/245 = 100 % | 0/87 = 0 % | 245/245 | 0/87 |
| LlamaIndex level 0 + Docling | deterministic | 158/158 = 100 % | 87/87 = 100 % | 158/158 | 87/87 |
| Unstructured pipeline (md only) | default | 109/109 = 100 % | 85/85 = 100 % | 129/129 (1) | 101/101 (1) |
| Unstructured pipeline (md only) | deterministic | 263/263 = 100 % | 85/85 = 100 % | n/a | n/a |

(1) Spike Unstructured scenario: md + pdf + docx, `source_version` = file mtime, pgvector. Not
comparable (see differences).

The LlamaIndex numbers equal the spike's exactly, including 88 live chunks after v3 and 87 chunks
in the re-ingest of v1.

Spans per run (same in every LlamaIndex mode and level): `ingest.run` 4, `ingest.parse` 57,
`ingest.chunk` 39, `ingest.embed` 4, `ingest.upsert` 4. Unstructured: `ingest.run` 4,
`ingest.parse` 49, `ingest.chunk` 49, `ingest.upsert` 49. Custody check: 0 content keys on any
span and 0 spans whose values hold the first 40 characters of any chunk text (every chunk of every
run was checked, on the raw spans of the in-memory exporter, before any custody exporter).

## Differences from the spike (honest notes)

- **Embeddings:** the spike used `intfloat/multilingual-e5-small` (needs torch); here
  `MockEmbedding(384)` (constant vectors). M1 and M2 do not depend on the vectors, retrieval
  quality is not measured here.
- **Vector store:** `SimpleVectorStore` (+ `SimpleDocumentStore`) persisted as JSON in a temp
  directory, not pgvector. Idempotence by document hash comes from the docstore upsert strategy;
  the spike did it with a hash query and delete + insert.
- **Parser:** the default path reads md as text, PDF with pypdf and DOCX from its XML (the
  Docling-free route; `pypdf` is now an explicit dev dependency, it was already transitive). The
  Docling run (optional, `--group docling`, OCR and table models off) gives the same counts here.
  The spike always used Docling converting to Markdown.
- **`source_id` keeps the extension** (`politicas/vacaciones.md`); the spike dropped it
  (`politicas/vacaciones`). Chunker version is the extra's, not `docling-<ver>/llamaindex-sentence-128-20`.
- **Span kinds:** the LlamaIndex extra does not emit `ingest.document` or `ingest.delete` (no
  hook; documented in the README). The deleted v3 document (`coche-empresa`) is still removed from
  the index by the docstore strategy, without a span. The spike emitted both by hand.
- **Unstructured:** md files only (the installed extra is `unstructured[md]`), no embedding
  step, local JSON destination instead of postgres, and every run reprocesses all files (the
  pipeline has no incremental mode). `source_version` is the corpus label (`with source_version`),
  not the mtime of the spike. With deterministic ids every file gets new ids in each version
  (the version is in the id), which is why M1's denominator (263) is larger than the default one (109):
  the library's own default ids do not depend on the version. M2 is 100 % in default mode as well
  because the pipeline re-hashes ids from content (as measured in the Unstructured mini-spike).
- **M2 definition detail:** a single forced re-ingest of v1, as the spike did. The spike's 87 (not 88)
  is reproduced; I did not investigate which chunk is left out.

## Findings (not fixed here, out of T5 scope)

- **Circular import in the LlamaIndex extra:** after `ctxflow_otel.init()`, importing
  `ctxflow_otel.ingest.llamaindex` before `llama_index.core` fails with `partially initialized module
  ... has no attribute 'install_handler'` (the post-import hook of `llama_index.core` fires while
  `ctxflow_otel.ingest.llamaindex` is still importing it). This is the order the README level 1
  shows (`init()`, then `from ctxflow_otel.ingest.llamaindex import ctxflow_transformations`).
  `run_llamaindex.py` imports `llama_index.core` first as a workaround.
- `source_version` is imported from `ctxflow_otel.ingest.common`; it is not in
  `ctxflow_otel.ingest.llamaindex.__all__`, although the README names it next to the LlamaIndex API.
- `unstructured_ingest.processes.connectors` must be imported before `Pipeline.from_configs`
  (empty destination registry otherwise), and `destination_connection_config` must be left out of
  `from_configs` for the local destination (library behaviour, not the extra).
