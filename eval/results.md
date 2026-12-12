# Evaluation results

Search under test: **baseline: chunk-level BM25 over the stored chunks**
Corpus: `corpus/`, 156 documents (FastAPI 0.168.0 docs, see `corpus/SOURCES.md`).

## Dev questions (40: 32 answerable, 8 unanswerable)

| Metric | Value |
|---|---|
| Hit rate @5 | 0.844 (27/32) |
| MRR @10 | 0.773 (over 32 answerable) |
| Multi-document, all files in top 5 | 0.625 (5/8) |
| Citation validity | 1.000 (200/200) |
| Correct refusal rate | 0.000 (0/8) |
| False refusal rate (answerable) | 0.000 (0/32) |

| Question type | Hit rate @5 |
|---|---|
| changes | 1.000 (11/11) |
| howto | 0.714 (10/14) |
| lookup | 0.857 (6/7) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 0.952 (20/21) |
| paraphrase (plain wording) | 0.636 (7/11) |

Missed (no expected file in top 5): q03, q05, q18, q21, q22

Answered but should refuse: q41, q42, q44, q45, q46, q48, q49, q50

## Held-out questions

Not evaluated in this run. They are reserved for a final check and must never be used for tuning (`--include-held-out` to score them).

## Notes

- Citation validity is strict: a citation needs a file that exists and a location (heading path, page or paragraph) that resolves inside it. A search that cites files only scores 0.
- The baseline is a BM25 keyword search with no embeddings and no abstention threshold. It shows the floor the real retriever has to beat. Since milestone 2 it ranks the stored chunks (heading path + text) and cites file + location; before that it ranked whole files and cited no location.
- Chunk hits are not de-duplicated by file: several chunks of one file can fill the top 5, which makes hit rate @5 and multi-document stricter than at file level.

### Earlier runs (dev questions)

| Commit | Search | Hit rate @5 | MRR @10 | Citation validity |
|---|---|---|---|---|
| 2cb95a2 (M1) | file-level BM25 | 0.781 (25/32) | 0.610 | 0.000 (0/200) |
| fa9e184 (M2, PR #4) | chunk-level BM25, 2146 chunks | 0.844 (27/32) | 0.763 | 1.000 (200/200) |
| M2 code includes (this run) | chunk-level BM25, 2187 chunks, code inlined | 0.844 (27/32) | 0.773 | 1.000 (200/200) |
