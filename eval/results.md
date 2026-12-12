# Evaluation results

Search under test: **baseline: file-level BM25 (pure Python)**
Corpus: `corpus/`, 156 documents (FastAPI 0.168.0 docs, see `corpus/SOURCES.md`).

## Dev questions (40: 32 answerable, 8 unanswerable)

| Metric | Value |
|---|---|
| Hit rate @5 | 0.781 (25/32) |
| MRR @10 | 0.610 (over 32 answerable) |
| Multi-document, all files in top 5 | 0.250 (2/8) |
| Citation validity | 0.000 (0/200) |
| Correct refusal rate | 0.000 (0/8) |
| False refusal rate (answerable) | 0.000 (0/32) |

| Question type | Hit rate @5 |
|---|---|
| changes | 0.545 (6/11) |
| howto | 0.857 (12/14) |
| lookup | 1.000 (7/7) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 0.857 (18/21) |
| paraphrase (plain wording) | 0.636 (7/11) |

Missed (no expected file in top 5): q03, q22, q23, q25, q26, q30, q36

Answered but should refuse: q41, q42, q44, q45, q46, q48, q49, q50

## Held-out questions

Not evaluated in this run. They are reserved for a final check and must never be used for tuning (`--include-held-out` to score them).

## Notes

- Citation validity is strict: a citation needs a file that exists and a location (heading path, page or paragraph) that resolves inside it. A search that cites files only scores 0.
- The baseline is a file-level BM25 keyword search with no chunking, no embeddings and no abstention threshold. It shows the floor the real retriever has to beat.
