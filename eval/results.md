# Evaluation results

Search under test: **semantic search, BAAI/bge-small-en-v1.5**
Corpus: `corpus/`, 156 documents (FastAPI 0.168.0 docs, see `corpus/SOURCES.md`).

## Dev questions (40: 32 answerable, 8 unanswerable)

| Metric | Value |
|---|---|
| Hit rate @5 | 0.938 (30/32) |
| MRR @10 | 0.876 (over 32 answerable) |
| Multi-document, all files in top 5 | 0.875 (7/8) |
| Citation validity | 1.000 (200/200) |
| Correct refusal rate | 0.000 (0/8) |
| False refusal rate (answerable) | 0.000 (0/32) |

| Question type | Hit rate @5 |
|---|---|
| changes | 1.000 (11/11) |
| howto | 0.929 (13/14) |
| lookup | 0.857 (6/7) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 1.000 (21/21) |
| paraphrase (plain wording) | 0.818 (9/11) |

Missed (no expected file in top 5): q09, q21

Answered but should refuse: q41, q42, q44, q45, q46, q48, q49, q50

## Held-out questions (10: 8 answerable, 2 unanswerable)

Final check only. Do not tune against these.

| Metric | Value |
|---|---|
| Hit rate @5 | 1.000 (8/8) |
| MRR @10 | 0.854 (over 8 answerable) |
| Multi-document, all files in top 5 | 0.500 (1/2) |
| Citation validity | 1.000 (50/50) |
| Correct refusal rate | 0.000 (0/2) |
| False refusal rate (answerable) | 0.000 (0/8) |

| Question type | Hit rate @5 |
|---|---|
| changes | 1.000 (3/3) |
| howto | 1.000 (2/2) |
| lookup | 1.000 (3/3) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 1.000 (7/7) |
| paraphrase (plain wording) | 1.000 (1/1) |

Answered but should refuse: q43, q47

## Model and chunk-setting comparison (dev questions only)

Written by `python -m eval.compare`; every row is a fresh index and a cold embedding cache. Reasoning and the chosen defaults: ADR 0005.

| Setup | Model | Chunk tokens / min chars | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc | Index time | Query p50 / p95 | DB size |
|---|---|---|---|---|---|---|---|---|---|---|---|
| bge | bge-small-en-v1.5 | 500 / 200 | 2187 | 0.938 | 0.849 | 1.000 | 0.818 | 0.750 | 214 s | 14 / 16 ms | 8 MB |
| arctic-xs | snowflake-arctic-embed-xs | 500 / 200 | 2187 | 0.938 | 0.789 | 1.000 | 0.818 | 0.500 | 115 s | 13 / 15 ms | 8 MB |
| minilm | all-MiniLM-L6-v2 | 500 / 200 | 2187 | 0.875 | 0.751 | 0.905 | 0.818 | 0.250 | 55 s | 13 / 14 ms | 8 MB |
| bge-300 | bge-small-en-v1.5 | 300 / 200 | 2530 | 0.938 | 0.876 | 1.000 | 0.818 | 0.875 | 263 s | 16 / 20 ms | 8 MB |
| bge-800 | bge-small-en-v1.5 | 800 / 200 | 2074 | 0.969 | 0.850 | 1.000 | 0.909 | 0.750 | 238 s | 16 / 18 ms | 8 MB |
| bge-min0 | bge-small-en-v1.5 | 500 / 0 | 2215 | 0.938 | 0.870 | 1.000 | 0.818 | 0.750 | 256 s | 17 / 19 ms | 8 MB |

BM25 over the same chunks (keyword baseline):

| Setup | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc |
|---|---|---|---|---|---|---|
| bge | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| arctic-xs | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| minilm | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| bge-300 | 2530 | 0.875 | 0.763 | 1.000 | 0.636 | 0.625 |
| bge-800 | 2074 | 0.844 | 0.780 | 0.952 | 0.636 | 0.625 |
| bge-min0 | 2215 | 0.844 | 0.773 | 0.952 | 0.636 | 0.750 |

## Notes

- Citation validity is strict: a citation needs a file that exists and a location (heading path, page or paragraph) that resolves inside it. A search that cites files only scores 0.
- The baseline is a BM25 keyword search with no embeddings and no abstention threshold. It shows the floor the real retriever has to beat. Since milestone 2 it ranks the stored chunks (heading path + text) and cites file + location; before that it ranked whole files and cited no location.
- Chunk hits are not de-duplicated by file: several chunks of one file can fill the top 5, which makes hit rate @5 and multi-document stricter than at file level.

### Earlier runs (dev questions)

| Commit | Search | Hit rate @5 | MRR @10 | Citation validity |
|---|---|---|---|---|
| 2cb95a2 (M1) | file-level BM25 | 0.781 (25/32) | 0.610 | 0.000 (0/200) |
| fa9e184 (M2, PR #4) | chunk-level BM25, 2146 chunks | 0.844 (27/32) | 0.763 | 1.000 (200/200) |
| M2 code includes | chunk-level BM25, 2187 chunks, code inlined | 0.844 (27/32) | 0.773 | 1.000 (200/200) |
| M3 (this run) | bge-small-en-v1.5, 300-token chunks, 2530 chunks | 0.938 (30/32) | 0.876 | 1.000 (200/200) |
