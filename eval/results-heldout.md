# Held-out results

Final-check scores on the 10 held-out questions (8 answerable, 2 unanswerable). Never tune against
these. `python -m eval.run --include-held-out` adds a run at the top of this file; nothing else
writes here, so `make eval` cannot overwrite it.

## 2026-12-13: milestone 3, semantic search (recorded from PROGRESS.md)

`bge-small-en-v1.5`, 300-token chunks, no abstention. The full table was lost when a later
`make eval` rewrote `results.md`, which is why this file now exists; only the summary numbers
below were kept in PROGRESS.md. No location-level number was recorded at the time.

| Metric | Value |
|---|---|
| Hit rate @5 | 1.000 (8/8) |
| MRR @10 | 0.854 |
| Multi-document, all files in top 5 | 1/2 |
| Citation validity | 50/50 |
