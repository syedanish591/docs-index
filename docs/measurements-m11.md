# Milestone 11, PR B: measurements (memory and indexing time)

Measured with `scripts/measure_gui.py` on the owner's Mac: the real `docs-index ui`
process, the real embedding model (from the local cache), synthetic Markdown files
(1000 per folder, built from paragraphs of the repo's docs),
connected through the HTTP API one after another. RSS is the resident memory of the app
process (`ps`), sampled every 0.5 s.

Machine: the owner's Mac (8 GB). The app embeds 8 passages at a time (see below). Idle (started, no folder): **88.6 MB**.

| Folder | Files | Chunks | Failed | Wait s | Indexing s | Total s | RSS peak MB | RSS after MB |
|---|---|---|---|---|---|---|---|---|
| 1 | 1000 | 1455 | 0 | 0.5 | 96.2 | 96.8 | 540.3 | 328.2 |
| 2 | 1000 | 1438 | 0 | 0.3 | 100.1 | 100.3 | 343.5 | 318.8 |
| 3 | 1000 | 1452 | 0 | 0.3 | 101.4 | 101.7 | 337.8 | 337.7 |
| corpus (repo docs, copied) | 155 | 2372 | 0 | 0.3 | 174.5 | 174.8 | 588.1 | 573.0 |

Shutdown with Ctrl+C: 0.4 s.

## Targets and what was found

| Question | Answer |
|---|---|
| Memory with **1 folder** of 1,000 files | peak 540 MB while indexing, **328 MB** once ready |
| Memory with **3 folders** of 1,000 files each | peak 344 MB during the third, **338 MB** once all three are ready (target: under 600 MB) |
| Time to index **1,000 files** (1,455 chunks, 1.2 MB of text, model already on disk) | **96 s** (about 10 files a second) |
| A content-heavy folder (the repo's own docs: 155 files, 2,372 chunks, code blocks, PDF and DOCX) | 175 s; peak 588 MB, 573 MB at rest, with the three folders above also connected |
| Ctrl+C with a page open | 0.4 s |

Memory follows **what is in the files, not how many folders** are connected: the model's working
memory grows with the batch size and the length of the passages. With the command line's batch of 32
passages the same repo-docs folder peaked at **1,385 MB** (1,034 MB at rest) in the app, and
`docs-index index corpus/` with no app at all peaks at **1.64 GB** (`/usr/bin/time -l`, 228 s): this
is how v1.0.0 already behaved, and the plan's 600 MB target would have been missed by any real
folder with long passages. So the app embeds **8 at a time** (`GUI_BATCH_SIZE`; `FastEmbedder` takes
a `batch_size`, default 32, so the CLI, the MCP server and the evaluation are unchanged). The price
is about 10% more indexing time (87 s to 96 s for 1,000 files, measured on the first folder in each
run). The numbers before the change, same machine and files:

| Folder | Indexing s | RSS peak MB | RSS after MB |
|---|---|---|---|
| 1 (1,000 files) | 87.1 | 399.7 | 356.3 |
| 2 | 95.2 | 364.1 | 330.5 |
| 3 | 96.6 | 343.1 | 343.0 |
| repo docs (155 files) | 200.4 | 1,384.9 | 1,033.8 |

Caveats: RSS is sampled every half second, so a shorter spike can be missed; the first folder's
peak includes loading the model and varied between runs (400 MB and 540 MB for the same files); the synthetic files are built from the
repo's own prose, 1 to 2 chunks each, and real documents may differ; the embedding cache was empty
(every chunk was embedded).
